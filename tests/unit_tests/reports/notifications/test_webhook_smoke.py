# Licensed to the Apache Software Foundation (ASF) under one
# or more contributor license agreements.  See the NOTICE file
# distributed with this work for additional information
# regarding copyright ownership.  The ASF licenses this file
# to you under the Apache License, Version 2.0 (the
# "License"); you may not use this file except in compliance
# with the License.  You may obtain a copy of the License at
#
#   http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing,
# software distributed under the License is distributed on an
# "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
# KIND, either express or implied.  See the License for the
# specific language governing permissions and limitations
# under the License.
"""
Smoke tests for the webhook notification system.

These tests verify the end-to-end ``send()`` flow of
:class:`~superset.reports.notifications.webhook.WebhookNotification`,
including feature-flag gating, URL validation, payload construction, and the
HTTP dispatch for both JSON-only and multipart (file-bearing) requests.
"""

from typing import Any

import pytest

from superset.reports.models import ReportRecipients, ReportRecipientType
from superset.reports.notifications.base import NotificationContent
from superset.reports.notifications.exceptions import (
    NotificationUnprocessableException,
)
from superset.reports.notifications.webhook import WebhookNotification
from superset.utils.core import HeaderDataType


@pytest.fixture
def header_data() -> HeaderDataType:
    return {
        "notification_format": "PNG",
        "notification_type": "Alert",
        "owners": [1],
        "notification_source": "test",
        "chart_id": 42,
        "dashboard_id": None,
        "slack_channels": None,
        "execution_id": "smoke-test-exec-id",
    }


def _make_notification(
    header_data: HeaderDataType,
    url: str = "https://hooks.example.com/webhook",
    *,
    csv: bytes | None = None,
    pdf: bytes | None = None,
    screenshots: list[bytes] | None = None,
) -> WebhookNotification:
    content = NotificationContent(
        name="Smoke Test Alert",
        header_data=header_data,
        description="Webhook smoke test payload",
        url="http://superset.example.com/report/1",
        text="Alert triggered",
        csv=csv,
        pdf=pdf,
        screenshots=screenshots,
    )
    return WebhookNotification(
        recipient=ReportRecipients(
            type=ReportRecipientType.WEBHOOK,
            recipient_config_json=f'{{"target": "{url}"}}',
        ),
        content=content,
    )


def test_send_json_payload_success(monkeypatch, header_data: HeaderDataType) -> None:
    """The full send() happy path dispatches a JSON POST and succeeds on 200."""

    class _MockApp:
        config = {
            "ALERT_REPORTS_WEBHOOK_HTTPS_ONLY": False,
            "ALERT_REPORTS_WEBHOOK_ALLOW_INTERNAL_HOSTS": True,
        }

    class _MockResponse:
        status_code = 200
        text = "OK"

    posted: list[dict[str, Any]] = []

    def _capture_post(*args: Any, **kwargs: Any) -> _MockResponse:
        posted.append({"args": args, "kwargs": kwargs})
        return _MockResponse()

    monkeypatch.setattr("superset.reports.notifications.webhook.current_app", _MockApp)
    monkeypatch.setattr(
        "superset.reports.notifications.webhook.feature_flag_manager.is_feature_enabled",
        lambda flag: True,
    )
    monkeypatch.setattr(
        "superset.reports.notifications.webhook.requests.post", _capture_post
    )

    notif = _make_notification(header_data)
    notif.send()

    assert len(posted) == 1
    call = posted[0]
    assert call["args"][0] == "https://hooks.example.com/webhook"
    assert "json" in call["kwargs"]
    payload = call["kwargs"]["json"]
    assert payload["name"] == "Smoke Test Alert"
    assert payload["header"]["notification_type"] == "Alert"
    assert payload["header"]["chart_id"] == 42


def test_send_multipart_with_files(monkeypatch, header_data: HeaderDataType) -> None:
    """send() uses multipart form data when files (csv/pdf/screenshots) are present."""

    class _MockApp:
        config = {
            "ALERT_REPORTS_WEBHOOK_HTTPS_ONLY": False,
            "ALERT_REPORTS_WEBHOOK_ALLOW_INTERNAL_HOSTS": True,
        }

    class _MockResponse:
        status_code = 200
        text = "OK"

    posted: list[dict[str, Any]] = []

    def _capture_post(*args: Any, **kwargs: Any) -> _MockResponse:
        posted.append({"args": args, "kwargs": kwargs})
        return _MockResponse()

    monkeypatch.setattr("superset.reports.notifications.webhook.current_app", _MockApp)
    monkeypatch.setattr(
        "superset.reports.notifications.webhook.feature_flag_manager.is_feature_enabled",
        lambda flag: True,
    )
    monkeypatch.setattr(
        "superset.reports.notifications.webhook.requests.post", _capture_post
    )

    notif = _make_notification(
        header_data,
        csv=b"col1,col2\n1,2",
        pdf=b"%PDF-1.4 fake",
        screenshots=[b"png-bytes"],
    )
    notif.send()

    assert len(posted) == 1
    call = posted[0]
    # Multipart sends use `data` + `files` instead of `json`
    assert "data" in call["kwargs"]
    assert "files" in call["kwargs"]
    files = call["kwargs"]["files"]
    file_names = [f[1][0] for f in files]
    assert "report.csv" in file_names
    assert "report.pdf" in file_names
    assert "screenshot_0.png" in file_names


def test_send_blocked_when_feature_flag_disabled(
    monkeypatch, header_data: HeaderDataType
) -> None:
    """send() raises when the ALERT_REPORT_WEBHOOK feature flag is off."""
    monkeypatch.setattr(
        "superset.reports.notifications.webhook.feature_flag_manager.is_feature_enabled",
        lambda flag: False,
    )
    # Eliminate backoff sleep delays so the test completes instantly
    monkeypatch.setattr("time.sleep", lambda _: None)

    notif = _make_notification(header_data)

    with pytest.raises(NotificationUnprocessableException):
        notif.send()


def test_send_raises_on_server_error(monkeypatch, header_data: HeaderDataType) -> None:
    """send() raises NotificationUnprocessableException on 5xx (retry-eligible)."""

    class _MockApp:
        config = {
            "ALERT_REPORTS_WEBHOOK_HTTPS_ONLY": False,
            "ALERT_REPORTS_WEBHOOK_ALLOW_INTERNAL_HOSTS": True,
        }

    class _MockResponse:
        status_code = 503
        text = "Service Unavailable"

    monkeypatch.setattr("superset.reports.notifications.webhook.current_app", _MockApp)
    monkeypatch.setattr(
        "superset.reports.notifications.webhook.feature_flag_manager.is_feature_enabled",
        lambda flag: True,
    )
    monkeypatch.setattr(
        "superset.reports.notifications.webhook.requests.post",
        lambda *args, **kwargs: _MockResponse(),
    )
    # Eliminate backoff sleep delays so the test completes instantly
    monkeypatch.setattr("time.sleep", lambda _: None)

    notif = _make_notification(header_data)

    with pytest.raises(NotificationUnprocessableException, match="503"):
        notif.send()
