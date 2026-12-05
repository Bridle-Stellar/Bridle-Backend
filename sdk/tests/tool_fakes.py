"""Fakes for the agent-tool tests: a relay (httpx MockTransport) and a
BridleClient whose pay/fetch results or errors are set by the test."""

import httpx

RELAY = "http://relay.test"


class Relay:
    def __init__(self, status=200, body=None):
        self.requests: list[httpx.Request] = []
        self.status, self.body = status, body if body is not None else {"ok": True}

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return httpx.Response(self.status, json=self.body)

    def factory(self):
        return lambda: httpx.AsyncClient(base_url=RELAY, headers={"X-API-Key": "brdl_test"}, transport=httpx.MockTransport(self.handle))


class FakeBridle:
    def __init__(self, pay_result=None, fetch_result=None, error=None):
        self.calls: list[tuple] = []
        self.pay_result, self.fetch_result, self.error = pay_result, fetch_result, error

    async def pay_async(self, **kwargs):
        self.calls.append(("pay", kwargs))
        if self.error:
            raise self.error
        return self.pay_result

    async def fetch_async(self, url, **kwargs):
        self.calls.append(("fetch", url, kwargs))
        if self.error:
            raise self.error
        return self.fetch_result
