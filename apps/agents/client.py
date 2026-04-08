"""
Agent client — communicates with remote host agents.
Raises typed exceptions so the worker can distinguish retryable vs permanent errors.
"""
import time
import structlog
import urllib.request
import urllib.error
import json
from django.conf import settings

logger = structlog.get_logger(__name__)


class AgentNetworkError(Exception):
    """Transient: network loss, timeout, 5xx. Should be retried."""


class AgentPermanentError(Exception):
    """Permanent: bad request, auth error, unknown command. No retry."""


class AgentClient:
    def __init__(self):
        self.base_url = getattr(settings, "AGENT_BASE_URL", "http://agent_simulator:8001")
        self.timeout = 30

    def execute(self, host: str, command_type: str, payload: dict, execution_id: str) -> dict:
        """
        Send command to agent and return result dict.
        Raises AgentNetworkError or AgentPermanentError on failure.
        """
        url = f"{self.base_url}/execute"
        data = json.dumps({
            "host": host,
            "command_type": command_type,
            "payload": payload,
            "execution_id": execution_id,
        }).encode("utf-8")

        req = urllib.request.Request(
            url,
            data=data,
            headers={"Content-Type": "application/json"},
            method="POST",
        )

        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                body = json.loads(resp.read().decode("utf-8"))
                logger.debug("agent_response", host=host, command_type=command_type,
                             status=resp.status)
                return body

        except urllib.error.HTTPError as exc:
            if exc.code in (408, 429, 500, 502, 503, 504):
                raise AgentNetworkError(f"HTTP {exc.code}: {exc.reason}") from exc
            else:
                raise AgentPermanentError(f"HTTP {exc.code}: {exc.reason}") from exc

        except urllib.error.URLError as exc:
            raise AgentNetworkError(f"URL error: {exc.reason}") from exc

        except TimeoutError as exc:
            raise AgentNetworkError("Agent connection timed out") from exc

        except Exception as exc:
            raise AgentNetworkError(f"Unexpected agent error: {exc}") from exc
