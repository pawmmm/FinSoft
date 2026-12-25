"""OpenAI's Responses API, transport only: one structured (JSON schema) response per call. The key comes from the
secret store and is sent only to OpenAI's host; errors carry OpenAI's code and message, never the key. Responses are
not stored by OpenAI for later retrieval (``store: false``)."""

import json
import urllib.error
import urllib.request

URL = "https://api.openai.com/v1/responses"


class OpenAIError(RuntimeError):
    def __init__(self, code, message, status=None):
        super().__init__(f"{code}: {message}")
        self.code, self.message, self.status = code, message, status


def urllib_transport(url, body, headers, timeout=90):
    request = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                     headers={"Content-Type": "application/json", **headers})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as error:
        try:
            return error.code, json.loads(error.read() or b"{}")
        except ValueError:
            return error.code, {}
    except (urllib.error.URLError, TimeoutError) as error:
        raise OpenAIError("unreachable", str(getattr(error, "reason", error))) from None


class OpenAI:
    """``transport(url, body, headers) -> (status, json)``."""

    def __init__(self, key, transport=None):
        if not key:
            raise OpenAIError("not_configured", "Enter an OpenAI API key first")
        self.key, self.transport = key, transport or urllib_transport

    def respond(self, model, instructions, text, schema, name):
        """(the parsed JSON answer, {input_tokens, output_tokens})."""
        body = {"model": model, "instructions": instructions, "input": text, "store": False,
                "text": {"format": {"type": "json_schema", "name": name, "schema": schema, "strict": True}}}
        status, data = self.transport(URL, body, {"Authorization": f"Bearer {self.key}"})
        data = data if isinstance(data, dict) else {}
        if status != 200 or data.get("error"):
            error = data.get("error") or {}
            raise OpenAIError(error.get("code") or error.get("type") or f"http_{status}", error.get("message") or "OpenAI refused the request",
                              status)
        if data.get("status") not in (None, "completed"):
            reason = (data.get("incomplete_details") or {}).get("reason") or data.get("status")
            raise OpenAIError("incomplete", f"The answer was not completed ({reason})", status)
        parts = []
        for item in data.get("output") or []:
            if item.get("type") != "message":
                continue
            for content in item.get("content") or []:
                if content.get("type") == "refusal":
                    raise OpenAIError("refusal", content.get("refusal") or "The model refused", status)
                if content.get("type") == "output_text":
                    parts.append(content.get("text") or "")
        try:
            answer = json.loads("".join(parts))
        except ValueError:
            raise OpenAIError("invalid_json", "The answer was not the JSON asked for", status) from None
        usage = data.get("usage") or {}
        return answer, {"input_tokens": int(usage.get("input_tokens") or 0), "output_tokens": int(usage.get("output_tokens") or 0)}
