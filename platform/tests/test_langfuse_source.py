import unittest
from http.client import IncompleteRead
from unittest import mock

from platform.app.langfuse_source import LangfuseTraceSource
from platform.app.langfuse_source import LangfuseHttpError
from platform.app.trace_source import TRACE_KEYS, SPAN_KEYS, SPAN_OPTIONAL_KEYS, to_epoch


class FakeTransport:
    def __init__(self, pages):
        self.pages = pages
        self.requests = []

    def __call__(self, url, params, headers):
        self.requests.append({"url": url, "params": params, "headers": headers})
        return self.pages.pop(0)


def observation(observation_id, trace_id="trace-1", **overrides):
    value = {
        "id": observation_id,
        "traceId": trace_id,
        "startTime": "2026-01-02T03:04:05Z",
        "endTime": "2026-01-02T03:04:07Z",
        "projectId": "project-1",
        "parentObservationId": None,
        "type": "AGENT",
        "isRootObservation": True,
        "name": "agent_run",
        "level": "DEFAULT",
        "model": "model-a",
        "usageDetails": {"input": 10, "output": 3},
        "costDetails": {"input": 0.1, "output": 0.2, "toolCall": 0.3},
        "totalCost": 0.6,
        "timeToFirstToken": 0.2,
        "metadata": {"ontology_id": "ontA", "raw_flags": '{"usage_estimated": true}', "verifier": '{"id": "v", "passed": true}'},
    }
    value.update(overrides)
    return value


class LangfuseTraceSourceTest(unittest.TestCase):
    def test_cursor_continues_after_empty_page(self):
        pages = [
            {"data": [observation("obs-1")], "meta": {"cursor": "cursor-1"}},
            {"data": [], "meta": {"cursor": "cursor-2"}},
            {"data": [], "meta": {"cursor": None}},
        ]
        transport = FakeTransport(pages)
        source = LangfuseTraceSource("https://langfuse.example", "pk", "sk", transport=transport)
        traces = list(source.list_traces({"start": "2026-01-01T00:00:00Z", "end": "2026-01-03T00:00:00Z"}, {}))

        self.assertEqual(1, len(traces))
        self.assertEqual(3, len(transport.requests))
        self.assertEqual("cursor-1", transport.requests[1]["params"]["cursor"])
        self.assertEqual("cursor-2", transport.requests[2]["params"]["cursor"])
        self.assertEqual(3, source.traversal["pages"])
        self.assertEqual(2, source.traversal["empty_pages"])
        self.assertEqual({"usage_estimated": True}, traces[0]["raw_flags"])

    def test_maps_langfuse_observation_to_kernel_contract(self):
        child = observation(
            "obs-2",
            parentObservationId="obs-1",
            isRootObservation=False,
            type="TOOL",
            name="api_call",
            usageDetails={"input": 0, "output": 0},
            metadata={"tool_name": "nbi.alarm_list", "tool_params": '{"ne_id": "NE-1"}'},
        )
        pages = [{"data": [observation("obs-1"), child], "meta": {"cursor": None}}]
        source = LangfuseTraceSource("https://langfuse.example", "pk", "sk", transport=FakeTransport(pages))
        trace = next(source.list_traces({"start": "2026-01-01T00:00:00Z", "end": "2026-01-03T00:00:00Z"}, {}))

        self.assertEqual(TRACE_KEYS, set(trace))
        self.assertEqual(2, len(trace["spans"]))
        self.assertEqual(SPAN_KEYS | SPAN_OPTIONAL_KEYS, set(trace["spans"][1]))
        self.assertEqual("obs-1", trace["spans"][1]["parent_id"])
        self.assertEqual("tool", trace["spans"][1]["kind"])
        self.assertEqual({"ne_id": "NE-1"}, trace["spans"][1]["tool_params"])

    def test_opencode_tool_span_maps_tool_key_and_input_dict(self):
        # opencode plugin shape: tool identity lives under metadata key `tool` and the
        # argument object is the TOOL observation's `input`.
        child = observation(
            "obs-2",
            parentObservationId="obs-1",
            isRootObservation=False,
            type="TOOL",
            name="bash",
            input={"command": "ls -la"},
            metadata={"tool": "bash"},
        )
        pages = [{"data": [observation("obs-1"), child], "meta": {"cursor": None}}]
        source = LangfuseTraceSource("https://langfuse.example", "pk", "sk", transport=FakeTransport(pages))
        trace = next(source.list_traces({"start": "2026-01-01T00:00:00Z", "end": "2026-01-03T00:00:00Z"}, {}))

        self.assertEqual("bash", trace["spans"][1]["tool_name"])
        self.assertEqual({"command": "ls -la"}, trace["spans"][1]["tool_params"])

    def test_opencode_tool_input_json_string_maps_to_params(self):
        # Langfuse API v2 / exports serialize observation input as a JSON string.
        child = observation(
            "obs-2",
            parentObservationId="obs-1",
            isRootObservation=False,
            type="TOOL",
            name="bash",
            input='{"command": "ls -la"}',
            metadata={"tool": "bash"},
        )
        pages = [{"data": [observation("obs-1"), child], "meta": {"cursor": None}}]
        source = LangfuseTraceSource("https://langfuse.example", "pk", "sk", transport=FakeTransport(pages))
        trace = next(source.list_traces({"start": "2026-01-01T00:00:00Z", "end": "2026-01-03T00:00:00Z"}, {}))

        self.assertEqual({"command": "ls -la"}, trace["spans"][1]["tool_params"])

    def test_tool_params_degrades_on_non_object_input(self):
        child = observation(
            "obs-2",
            parentObservationId="obs-1",
            isRootObservation=False,
            type="TOOL",
            name="bash",
            input="plain prompt text",
            metadata={"tool": "bash"},
        )
        pages = [{"data": [observation("obs-1"), child], "meta": {"cursor": None}}]
        source = LangfuseTraceSource("https://langfuse.example", "pk", "sk", transport=FakeTransport(pages))
        trace = next(source.list_traces({"start": "2026-01-01T00:00:00Z", "end": "2026-01-03T00:00:00Z"}, {}))

        self.assertEqual("bash", trace["spans"][1]["tool_name"])
        self.assertIsNone(trace["spans"][1]["tool_params"])

    def test_tool_name_falls_back_to_observation_name(self):
        child = observation(
            "obs-2",
            parentObservationId="obs-1",
            isRootObservation=False,
            type="TOOL",
            name="read_file",
        )
        pages = [{"data": [observation("obs-1"), child], "meta": {"cursor": None}}]
        source = LangfuseTraceSource("https://langfuse.example", "pk", "sk", transport=FakeTransport(pages))
        trace = next(source.list_traces({"start": "2026-01-01T00:00:00Z", "end": "2026-01-03T00:00:00Z"}, {}))

        self.assertEqual("read_file", trace["spans"][1]["tool_name"])
        self.assertIsNone(trace["spans"][1]["tool_params"])

    def test_tool_params_not_mapped_for_non_tool_observation(self):
        child = observation(
            "obs-2",
            parentObservationId="obs-1",
            isRootObservation=False,
            type="GENERATION",
            name="opencode.generation",
            input={"prompt": "not tool params"},
            metadata={"tool": "llm_call"},
        )
        pages = [{"data": [observation("obs-1"), child], "meta": {"cursor": None}}]
        source = LangfuseTraceSource("https://langfuse.example", "pk", "sk", transport=FakeTransport(pages))
        trace = next(source.list_traces({"start": "2026-01-01T00:00:00Z", "end": "2026-01-03T00:00:00Z"}, {}))

        self.assertEqual("llm_call", trace["spans"][1]["tool_name"])
        self.assertIsNone(trace["spans"][1]["tool_params"])

    def test_metadata_tool_params_win_over_input_dict(self):
        child = observation(
            "obs-2",
            parentObservationId="obs-1",
            isRootObservation=False,
            type="TOOL",
            name="api_call",
            input={"command": "from-input"},
            metadata={"tool_name": "nbi.alarm_list", "tool_params": '{"ne_id": "NE-1"}'},
        )
        pages = [{"data": [observation("obs-1"), child], "meta": {"cursor": None}}]
        source = LangfuseTraceSource("https://langfuse.example", "pk", "sk", transport=FakeTransport(pages))
        trace = next(source.list_traces({"start": "2026-01-01T00:00:00Z", "end": "2026-01-03T00:00:00Z"}, {}))

        self.assertEqual("nbi.alarm_list", trace["spans"][1]["tool_name"])
        self.assertEqual({"ne_id": "NE-1"}, trace["spans"][1]["tool_params"])

    def test_missing_fields_are_not_fabricated(self):
        pages = [{"data": [observation("obs-1")], "meta": {"cursor": None}}]
        source = LangfuseTraceSource("https://langfuse.example", "pk", "sk", transport=FakeTransport(pages))
        trace = next(source.list_traces({"start": "2026-01-01T00:00:00Z", "end": "2026-01-03T00:00:00Z"}, {}))

        self.assertIsNone(trace["golden_answer"])
        self.assertIsNone(trace["embedding"])
        self.assertIsNone(trace["spans"][0]["tokens_system_prompt"])
        self.assertIsNone(trace["spans"][0]["agent"])
        self.assertIsNone(trace["spans"][0]["operation"])
        self.assertIsNone(trace["spans"][0]["tool_name"])
        self.assertIsNone(trace["spans"][0]["tool_params"])

    def test_agent_operation_map_from_metadata_when_present(self):
        pages = [{"data": [observation("obs-1", metadata={"agent": "router", "operation": "dispatch"})],
                  "meta": {"cursor": None}}]
        source = LangfuseTraceSource("https://langfuse.example", "pk", "sk", transport=FakeTransport(pages))
        trace = next(source.list_traces({"start": "2026-01-01T00:00:00Z", "end": "2026-01-03T00:00:00Z"}, {}))

        self.assertEqual("router", trace["spans"][0]["agent"])
        self.assertEqual("dispatch", trace["spans"][0]["operation"])

    def test_empty_page_without_cursor_is_terminal(self):
        pages = [{"data": [], "meta": {}}]
        source = LangfuseTraceSource("https://langfuse.example", "pk", "sk", transport=FakeTransport(pages))
        traces = list(source.list_traces({"start": "2026-01-01T00:00:00Z", "end": "2026-01-03T00:00:00Z"}, {}))

        self.assertEqual([], traces)
        self.assertEqual(1, source.traversal["pages"])
        self.assertEqual(1, source.traversal["empty_pages"])

    def test_non_empty_page_without_cursor_is_terminal(self):
        pages = [{"data": [observation("obs-1")], "meta": {}}]
        source = LangfuseTraceSource("https://langfuse.example", "pk", "sk", transport=FakeTransport(pages))
        traces = list(source.list_traces({"start": "2026-01-01T00:00:00Z", "end": "2026-01-03T00:00:00Z"}, {}))

        self.assertEqual(1, len(traces))
        self.assertEqual(0, source.traversal["empty_pages"])

    def test_incomplete_trace_is_skipped_and_reported(self):
        child = observation(
            "obs-2",
            parentObservationId="obs-missing",
            isRootObservation=False,
        )
        pages = [{"data": [child], "meta": {"cursor": None}}]
        source = LangfuseTraceSource("https://langfuse.example", "pk", "sk", transport=FakeTransport(pages))
        traces = list(source.list_traces({"start": "2026-01-01T00:00:00Z", "end": "2026-01-03T00:00:00Z"}, {}))

        self.assertEqual([], traces)
        self.assertEqual(1, source.traversal["incomplete_traces"])

    def test_retries_rate_limit_once(self):
        class RetryTransport(FakeTransport):
            def __init__(self):
                super().__init__([{"data": [], "meta": {"cursor": None}}])
                self.calls = 0

            def __call__(self, url, params, headers):
                self.calls += 1
                if self.calls == 1:
                    raise LangfuseHttpError(429, "rate limited")
                return super().__call__(url, params, headers)

        transport = RetryTransport()
        source = LangfuseTraceSource("https://langfuse.example", "pk", "sk", transport=transport, retry_backoff_seconds=0)
        list(source.list_traces({"start": "2026-01-01T00:00:00Z", "end": "2026-01-03T00:00:00Z"}, {}))

        self.assertEqual(2, transport.calls)

    def test_429_honors_server_retry_after(self):
        class RateLimitTransport(FakeTransport):
            def __init__(self):
                super().__init__([{"data": [], "meta": {"cursor": None}}])
                self.calls = 0

            def __call__(self, url, params, headers):
                self.calls += 1
                if self.calls <= 2:
                    raise LangfuseHttpError(
                        429,
                        '{"message":"Rate limit exceeded","code":"rate_limited",'
                        '"details":{"retryAfterSeconds":7,"limit":30,"remaining":0}}',
                    )
                return super().__call__(url, params, headers)

        transport = RateLimitTransport()
        source = LangfuseTraceSource("https://langfuse.example", "pk", "sk", transport=transport)
        sleeps = []
        with mock.patch("platform.app.langfuse_source.time.sleep", side_effect=sleeps.append):
            list(source.list_traces({"start": "2026-01-01T00:00:00Z", "end": "2026-01-03T00:00:00Z"}, {}))

        self.assertEqual(3, transport.calls)
        # Server hint wins over the client-side exponential backoff.
        self.assertEqual([7.0, 7.0], sleeps)

    def test_429_retry_after_is_capped(self):
        class HugeRetryAfterTransport(FakeTransport):
            def __init__(self):
                super().__init__([{"data": [], "meta": {"cursor": None}}])
                self.calls = 0

            def __call__(self, url, params, headers):
                self.calls += 1
                if self.calls == 1:
                    raise LangfuseHttpError(
                        429,
                        '{"details":{"retryAfterSeconds":99999}}',
                    )
                return super().__call__(url, params, headers)

        transport = HugeRetryAfterTransport()
        source = LangfuseTraceSource("https://langfuse.example", "pk", "sk", transport=transport)
        sleeps = []
        with mock.patch("platform.app.langfuse_source.time.sleep", side_effect=sleeps.append):
            list(source.list_traces({"start": "2026-01-01T00:00:00Z", "end": "2026-01-03T00:00:00Z"}, {}))

        self.assertEqual([120.0], sleeps)

    def test_429_without_retry_after_uses_backoff(self):
        class BareRateLimitTransport(FakeTransport):
            def __init__(self):
                super().__init__([{"data": [], "meta": {"cursor": None}}])
                self.calls = 0

            def __call__(self, url, params, headers):
                self.calls += 1
                if self.calls == 1:
                    raise LangfuseHttpError(429, "rate limited")
                return super().__call__(url, params, headers)

        transport = BareRateLimitTransport()
        source = LangfuseTraceSource(
            "https://langfuse.example", "pk", "sk",
            transport=transport, retry_backoff_seconds=0.5,
        )
        sleeps = []
        with mock.patch("platform.app.langfuse_source.time.sleep", side_effect=sleeps.append):
            list(source.list_traces({"start": "2026-01-01T00:00:00Z", "end": "2026-01-03T00:00:00Z"}, {}))

        self.assertEqual([0.5], sleeps)

    def test_retries_incomplete_http_read_once(self):
        class IncompleteReadTransport(FakeTransport):
            def __init__(self):
                super().__init__([{"data": [], "meta": {"cursor": None}}])
                self.calls = 0

            def __call__(self, url, params, headers):
                self.calls += 1
                if self.calls == 1:
                    raise IncompleteRead(b"partial", expected=100)
                return super().__call__(url, params, headers)

        transport = IncompleteReadTransport()
        source = LangfuseTraceSource(
            "https://langfuse.example",
            "pk",
            "sk",
            transport=transport,
            retry_backoff_seconds=0,
        )
        list(source.list_traces({"start": "2026-01-01T00:00:00Z", "end": "2026-01-03T00:00:00Z"}, {}))

        self.assertEqual(2, transport.calls)

    def test_duplicate_observation_ids_dedup_deterministic_regardless_of_page_order(self):
        earlier = observation("obs-1", startTime="2026-01-02T03:04:05Z", endTime="2026-01-02T03:04:07Z")
        later = observation("obs-1", startTime="2026-01-02T03:05:05Z", endTime="2026-01-02T03:05:07Z")

        def run(pages):
            source = LangfuseTraceSource("https://langfuse.example", "pk", "sk", transport=FakeTransport(pages))
            traces = list(source.list_traces({"start": "2026-01-01T00:00:00Z", "end": "2026-01-03T00:00:00Z"}, {}))
            return source, traces

        forward, traces_forward = run([
            {"data": [dict(earlier)], "meta": {"cursor": "cursor-1"}},
            {"data": [dict(later)], "meta": {"cursor": None}},
        ])
        reverse, traces_reverse = run([
            {"data": [dict(later)], "meta": {"cursor": "cursor-1"}},
            {"data": [dict(earlier)], "meta": {"cursor": None}},
        ])

        self.assertEqual(1, len(traces_forward))
        self.assertEqual(traces_forward, traces_reverse)
        self.assertEqual(1, len(traces_forward[0]["spans"]))
        self.assertEqual(to_epoch(earlier["startTime"]), traces_forward[0]["spans"][0]["ts_start"])
        self.assertEqual(to_epoch(earlier["endTime"]), traces_forward[0]["spans"][0]["ts_end"])
        self.assertEqual(1, forward.traversal["duplicate_observation_ids"])
        self.assertEqual(2, forward.traversal["observations"])
        self.assertEqual(0, forward.traversal["conflict_trace_ids"])
        self.assertEqual(0, reverse.traversal["conflict_trace_ids"])

    def test_conflicting_duplicate_marks_trace_incomplete(self):
        original = observation("obs-1")
        conflicting = observation("obs-1", name="mutated", startTime="2026-01-02T03:06:05Z")
        pages = [{"data": [original, conflicting], "meta": {"cursor": None}}]
        source = LangfuseTraceSource("https://langfuse.example", "pk", "sk", transport=FakeTransport(pages))
        traces = list(source.list_traces({"start": "2026-01-01T00:00:00Z", "end": "2026-01-03T00:00:00Z"}, {}))

        self.assertEqual([], traces)
        self.assertEqual(1, source.traversal["duplicate_observation_ids"])
        self.assertEqual(1, source.traversal["conflict_trace_ids"])
        self.assertEqual(1, source.traversal["incomplete_traces"])
        self.assertEqual(["trace-1"], source.traversal["incomplete_trace_ids"])

    def test_conflict_on_one_observation_drops_whole_trace(self):
        root = observation("obs-1")
        child = observation("obs-2", parentObservationId="obs-1", isRootObservation=False, type="TOOL", name="api_call")
        conflicting_child = observation("obs-2", parentObservationId="obs-1", isRootObservation=False, type="TOOL", name="mutated")
        pages = [{"data": [root, child, conflicting_child], "meta": {"cursor": None}}]
        source = LangfuseTraceSource("https://langfuse.example", "pk", "sk", transport=FakeTransport(pages))
        traces = list(source.list_traces({"start": "2026-01-01T00:00:00Z", "end": "2026-01-03T00:00:00Z"}, {}))

        self.assertEqual([], traces)
        self.assertEqual(1, source.traversal["conflict_trace_ids"])
        self.assertEqual(1, source.traversal["incomplete_traces"])

    def test_builds_from_endpoint_config(self):
        profile = {"baseUrl": "https://langfuse.example", "capabilities": {"observationsApi": "v2"}}
        endpoints = {
            "endpoints": {"observations": {"list": {"path": "/custom/observations", "query": {"fields": "core,basic", "expandMetadata": "ontology_id"}}}},
            "limits": {"observationsPageSizeDefault": 77},
        }
        keys = {"publicKey": "pk", "secretKey": "sk"}
        source = LangfuseTraceSource.from_config(profile, endpoints, keys)

        self.assertEqual("https://langfuse.example", source.base_url)
        self.assertEqual("/custom/observations", source.observations_path)
        self.assertEqual("core,basic", source.fields)
        self.assertEqual("ontology_id", source.expand_metadata)
        self.assertEqual(77, source.page_size)


if __name__ == "__main__":
    unittest.main()
