import hashlib
from io import BytesIO
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).parents[1]))
import cleanup_wangly_s3 as m

PREFIX = "outputs/sirui/published/obsolete-benchmark/"


def identity(key, body=b"same"):
    return dict(key=key, bytes=len(body), etag='"etag"', modified="fixed", uid="1007", mode="33152")


def row(name="one", *, source=None):
    value = dict(target=identity(PREFIX + name), classification="obsolete", reason="终止且无恢复用途",
                 proof="已保存的终止记录与保留集合")
    if source:
        value.update(classification="duplicate", retained_source=identity(source))
    return value


class Fake:
    def __init__(self):
        self.deleted, self.calls, self.bodies = [], [], {}
        self.versioning = False
        self.receipt = None

    def account(self):
        return {"details": {"versioning": self.versioning, "versioningSuspended": False}}

    def head(self, key):
        return identity(key, self.bodies.get(key, b"same"))

    def hash(self, value):
        self.calls.append(("hash", value["key"]))
        return hashlib.sha256(self.bodies.get(value["key"], b"same")).hexdigest()

    def absent(self, key):
        return key in self.deleted

    def delete(self, value):
        assert json.loads(self.receipt.read_text(encoding="utf-8"))["prepared"]["key"] == value["key"]
        self.deleted.append(value["key"])


class CleanupTests(unittest.TestCase):
    def test_explicit_key_range_uses_start_after_and_records_its_boundary(self):
        client = object.__new__(m.Objects)
        xml = ('<ListBucketResult><IsTruncated>false</IsTruncated><Contents>'
               f'<Key>{PREFIX}b</Key><Size>4</Size><ETag>"etag"</ETag>'
               '<LastModified>2026-10-15T00:00:00Z</LastModified></Contents></ListBucketResult>')
        with patch.object(client, 'request', return_value=BytesIO(xml.encode())) as request:
            result = client.page(PREFIX, start_after=PREFIX + 'a', limit=100)
        self.assertEqual(request.call_args.kwargs['params']['start-after'], PREFIX + 'a')
        self.assertNotIn('continuation-token', request.call_args.kwargs['params'])
        self.assertEqual(result['start_after'], PREFIX + 'a')
        self.assertEqual(result['rows'][0]['key'], PREFIX + 'b')
        self.assertTrue(result['complete'])

    def test_key_range_rejects_out_of_scope_keys_and_continuation_tokens(self):
        client = object.__new__(m.Objects)
        for kwargs in ({'start_after': 'another/account/a'},
                       {'start_after': PREFIX, 'token': 'opaque-token'},
                       {'start_after': PREFIX, 'prefix': ''}):
            values = dict(prefix=PREFIX, **{k: v for k, v in kwargs.items() if k != 'prefix'})
            if 'prefix' in kwargs:
                values['prefix'] = kwargs['prefix']
            with patch.object(client, 'request') as request, self.assertRaises(ValueError):
                client.page(**values)
            request.assert_not_called()

    def test_key_range_rejects_rows_or_children_before_the_boundary(self):
        client = object.__new__(m.Objects)
        for content in (f'<Contents><Key>{PREFIX}a</Key><Size>0</Size></Contents>',
                        f'<CommonPrefixes><Prefix>{PREFIX}a/</Prefix></CommonPrefixes>'):
            xml = '<ListBucketResult><IsTruncated>false</IsTruncated>' + content + '</ListBucketResult>'
            with patch.object(client, 'request', return_value=BytesIO(xml.encode())), self.assertRaises(ValueError):
                client.page(PREFIX, start_after=PREFIX + 'b')

    def test_default_page_retains_opaque_continuation_behavior(self):
        client = object.__new__(m.Objects)
        xml = b'<ListBucketResult><IsTruncated>false</IsTruncated></ListBucketResult>'
        with patch.object(client, 'request', return_value=BytesIO(xml)) as request:
            result = client.page(PREFIX, token='opaque-token')
        self.assertEqual(request.call_args.kwargs['params']['continuation-token'], 'opaque-token')
        self.assertNotIn('start-after', request.call_args.kwargs['params'])
        self.assertNotIn('start_after', result)

    def test_entrypoint_runs_in_isolated_base_python(self):
        result = subprocess.run([sys.executable, "-I", "-B", str(Path(m.__file__)), "--help"],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("inventory", result.stdout)

    def apply(self, client, entries, folder):
        plan = dict(schema="wangly-s3-cleanup-v1", bucket="wangly", allowed_prefixes=[PREFIX],
                    entries=entries, max_delete_bytes=sum(r["target"]["bytes"] for r in entries))
        path = Path(folder) / "plan.json"
        m.write_json(path, plan)
        client.receipt = Path(folder) / "receipt.json"
        return m.apply(client, path, client.receipt, m.digest(path), reference_check=lambda paths: None)

    def test_root_scans_and_path_escape_are_rejected(self):
        for value in ("", "outputs/", "outputs/sirui/../", "/outputs/sirui/a/", "another/user/private/"):
            with self.assertRaises(ValueError):
                m.task_prefix(value)

    def test_formal_outputs_and_environment_are_always_protected(self):
        for prefix in (*m.PROTECTED,
                       "outputs/sirui/published/szse-model328-factor-bank/model328-preparation-20261012T0328Z/"):
            value = row()
            value["target"] = identity(prefix + "data.parquet")
            with self.assertRaises(ValueError):
                m.allowed_target(value, {"allowed_prefixes": ["outputs/sirui/"]})

    def test_source_must_be_owned_and_distinct(self):
        value = row(source=PREFIX + "one")
        with self.assertRaises(ValueError):
            m.allowed_target(value, {"allowed_prefixes": [PREFIX]})
        value = row(source=PREFIX + "retained")
        value["retained_source"]["uid"] = "1005"
        with self.assertRaises(ValueError):
            m.allowed_target(value, {"allowed_prefixes": [PREFIX]})

    def test_content_difference_prevents_any_delete(self):
        client = Fake()
        source = PREFIX + "retained"
        client.bodies[source] = b"else"
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(ValueError):
                self.apply(client, [row(source=source)], folder)
        self.assertEqual(client.deleted, [])

    def test_retained_source_cannot_be_another_target(self):
        client = Fake()
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(ValueError):
                self.apply(client, [row(source=PREFIX + "two"), row("two")], folder)
        self.assertFalse(client.deleted)

    def test_versioning_requires_a_separate_policy(self):
        client = Fake()
        client.versioning = True
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(ValueError):
                self.apply(client, [row()], folder)
        self.assertFalse(client.deleted)

    def test_success_preserves_a_durable_recovery_mapping(self):
        client = Fake()
        with tempfile.TemporaryDirectory() as folder:
            result = self.apply(client, [row(source=PREFIX + "retained")], folder)
            self.assertTrue(result["complete"])
            self.assertEqual(result["removed_bytes"], 4)
            self.assertEqual(result["removed"][0]["retained_source"]["key"], PREFIX + "retained")
            self.assertEqual(client.calls.count(("hash", PREFIX + "retained")), 2)

    def test_storage_refusal_leaves_prepared_receipt_and_target(self):
        class Refused(Fake):
            def delete(self, value):
                raise m.StorageError(412, "PreconditionFailed")
        client = Refused()
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(m.StorageError):
                self.apply(client, [row()], folder)
            receipt = json.loads(client.receipt.read_text(encoding="utf-8"))
            self.assertEqual(receipt["prepared"]["key"], PREFIX + "one")
            self.assertFalse(receipt["removed"])
        self.assertFalse(client.deleted)

    def test_inventory_resumes_the_persisted_token(self):
        class Pages:
            def __init__(self): self.tokens, self.limits = [], []
            def page(self, prefix, token=None, limit=1000):
                self.tokens.append(token)
                self.limits.append(limit)
                return dict(rows=[dict(key=PREFIX + ("a" if token is None else "b"), bytes=3)],
                            children=[], complete=token is not None, next_token="next" if token is None else None)
        client = Pages()
        with tempfile.TemporaryDirectory() as folder:
            first = m.inventory(client, PREFIX, folder, max_pages=1)
            second = m.inventory(client, PREFIX, folder, max_pages=1, page_size=100)
            self.assertFalse(first["complete"])
            self.assertTrue(second["complete"])
            self.assertEqual(second["logical_bytes"], 6)
            self.assertEqual(client.tokens, [None, "next"])
            self.assertEqual(client.limits, [1000, 100])

    def test_duplicate_key_across_pages_does_not_advance_receipt(self):
        class Pages:
            def page(self, prefix, token=None, limit=1000):
                return dict(rows=[dict(key=PREFIX + "a", bytes=3)], children=[], complete=False,
                            next_token="next" if token is None else "different")
        with tempfile.TemporaryDirectory() as folder:
            result = m.inventory(Pages(), PREFIX, folder, max_pages=2)
            self.assertEqual(result["objects"], 1)
            self.assertFalse(result["complete"])
            self.assertTrue(result["error"])

    def test_tree_inventory_resumes_directory_queue_and_counts_each_object_once(self):
        class Directories:
            def __init__(self): self.calls = []
            def page(self, prefix, token=None, delimiter=None, limit=1000):
                self.calls.append((prefix, token, delimiter))
                if prefix == PREFIX:
                    return dict(rows=[dict(key=PREFIX + "control.json", bytes=2)],
                                children=[PREFIX + "data/"], complete=True, next_token=None)
                return dict(rows=[dict(key=prefix + ("a" if token is None else "b"), bytes=3)],
                            children=[], complete=token is not None, next_token="next" if token is None else None)
        client = Directories()
        with tempfile.TemporaryDirectory() as folder:
            first = m.tree_inventory(client, PREFIX, Path(folder), max_pages=2)
            self.assertFalse(first["complete"])
            self.assertEqual(first["pending"], [PREFIX + "data/"])
            progress = Path(folder) / "progress.json"
            legacy = json.loads(progress.read_text(encoding="utf-8"))
            for name in ("blocked", "resumes", "request_failures"):
                legacy.pop(name, None)
            m.write_json(progress, legacy)
            second = m.tree_inventory(client, PREFIX, Path(folder))
            self.assertTrue(second["complete"])
            self.assertEqual(second["logical_bytes"], 8)
            self.assertEqual(second["objects"], 3)
            self.assertEqual(second["directories_complete"], 2)
            self.assertEqual(client.calls[-1], (PREFIX + "data/", "next", "/"))

    def test_tree_inventory_rejects_repeated_or_escaped_child_without_advancing(self):
        class Directories:
            def __init__(self, children): self.children = children
            def page(self, prefix, **kwargs):
                return dict(rows=[], children=self.children, complete=True, next_token=None)
        for children in ([PREFIX], ["outputs/sirui/other/"], [PREFIX + "a/b/"], [PREFIX + "a/"] * 2):
            with tempfile.TemporaryDirectory() as folder:
                result = m.tree_inventory(Directories(children), PREFIX, Path(folder))
                self.assertEqual(result["pages"], 0)
                self.assertTrue(result["error"])
                self.assertFalse(result["complete"])

    def test_tree_timeout_preserves_partial_token_and_scans_other_directories(self):
        class Directories:
            def __init__(self): self.refuse = True
            def page(self, prefix, token=None, **kwargs):
                if prefix == PREFIX:
                    return dict(rows=[], children=[PREFIX + "a/", PREFIX + "b/"], complete=True, next_token=None)
                if prefix == PREFIX + "a/" and token == "second" and self.refuse:
                    raise m.StorageError(0, "TimeoutError")
                return dict(rows=[dict(key=prefix + ("first" if token is None else "second"), bytes=3)],
                            children=[], complete=prefix.endswith("b/") or token == "second",
                            next_token="second" if token is None else None)
        client = Directories()
        with tempfile.TemporaryDirectory() as folder:
            first = m.tree_inventory(client, PREFIX, Path(folder))
            self.assertEqual(first["objects"], 2)
            self.assertFalse(first["complete"])
            self.assertEqual(first["blocked"][0]["prefix"], PREFIX + "a/")
            self.assertEqual(first["blocked"][0]["next_token"], "second")
            client.refuse = False
            second = m.tree_inventory(client, PREFIX, Path(folder))
            self.assertTrue(second["complete"])
            self.assertEqual(second["objects"], 3)
            self.assertEqual(second["logical_bytes"], 9)

    def test_repeated_tree_timeout_is_attempted_once_per_invocation(self):
        class Refused:
            def __init__(self): self.calls = 0
            def page(self, prefix, **kwargs):
                self.calls += 1
                raise m.StorageError(0, "TimeoutError")
        client = Refused()
        with tempfile.TemporaryDirectory() as folder:
            first = m.tree_inventory(client, PREFIX, Path(folder))
            second = m.tree_inventory(client, PREFIX, Path(folder))
            self.assertEqual(client.calls, 2)
            self.assertEqual(second["request_failures"][PREFIX], 2)
            self.assertFalse(second["complete"])

    def test_list_body_timeout_is_reported_as_a_storage_error(self):
        class Response:
            def __enter__(self): return self
            def __exit__(self, *args): pass
            def read(self): raise TimeoutError("list body stalled")
        client = object.__new__(m.Objects)
        client.request = lambda *args, **kwargs: Response()
        with self.assertRaises(m.StorageError) as caught:
            client.page(PREFIX)
        self.assertEqual(caught.exception.status, 0)
        self.assertEqual(caught.exception.code, "TimeoutError")

    def test_server_or_permission_refusal_stops_the_task_segment(self):
        class Refused:
            def page(self, prefix, **kwargs):
                raise m.StorageError(403, "AccessDenied")
        with tempfile.TemporaryDirectory() as folder:
            result = m.tree_inventory(Refused(), PREFIX, Path(folder))
            self.assertEqual(result["pending"], [PREFIX])
            self.assertFalse(result["blocked"])
            self.assertIn("AccessDenied", result["error"])

    def test_signing_encodes_object_names_and_binds_delete_condition(self):
        client = object.__new__(m.Objects)
        client.endpoint, client.access, client.secret, client.timeout = "https://example.invalid", "example", "secret", 1
        with patch.object(m.urllib.request, "urlopen", return_value="response") as opening:
            self.assertEqual(client.request("DELETE", "/wangly/date=2026-01-01/a b", headers={"If-Match": '"etag"'}), "response")
        request = opening.call_args.args[0]
        self.assertTrue(request.full_url.endswith("date%3D2026-01-01/a%20b"))
        self.assertEqual(request.get_method(), "DELETE")
        self.assertIn("if-match", request.get_header("Authorization"))

    def native_entry(self, key="data.parquet", *, kind="file"):
        return dict(status="success", type=kind, size=3, key=key, etag="etag",
                    lastModified="2026-10-15T08:00:00+08:00", url="https://example.invalid/wangly/" + PREFIX)

    def native_runner(self, entries, *, returncode=0):
        return lambda *args, **kwargs: SimpleNamespace(returncode=returncode,
            stdout=b"\n".join(json.dumps(entry).encode() for entry in entries))

    def test_native_listing_preserves_relative_keys_and_reuses_complete_result(self):
        client = Fake()
        entry = self.native_entry("date=2026-01-01/a b+c%2F.parquet")
        calls = []
        def runner(argv, **kwargs):
            calls.append((argv, kwargs))
            return self.native_runner([entry])()
        with tempfile.TemporaryDirectory() as folder:
            first = m.mc_inventory(client, PREFIX, Path(folder), runner=runner)
            second = m.mc_inventory(client, PREFIX, Path(folder), runner=runner)
            self.assertTrue(second["complete"])
            self.assertEqual(second["logical_bytes"], 3)
            page = json.loads((Path(folder) / "page-00001.json").read_text(encoding="utf-8"))
            self.assertEqual(page["rows"][0]["key"], PREFIX + entry["key"])
            self.assertEqual(page["rows"][0]["modified"], "2026-10-15T00:00:00.000Z")
            self.assertEqual(page["rows"][0]["etag"], '"etag"')
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0][0][-1], "sirui-wangly/wangly/" + PREFIX)
            self.assertEqual(calls[0][1]["stderr"], subprocess.DEVNULL)

    def test_native_folder_marker_is_verified_by_head(self):
        class Client:
            def head(self, key):
                if key != PREFIX:
                    raise m.StorageError(404, "NoSuchKey")
                return dict(key=key, bytes=0, etag='"empty"', modified="Thu, 15 Oct 2026 00:00:00 GMT")
        entries = [self.native_entry("/", kind="folder"), self.native_entry("virtual/", kind="folder")]
        with tempfile.TemporaryDirectory() as folder:
            result = m.mc_inventory(Client(), PREFIX, Path(folder), runner=self.native_runner(entries))
            self.assertTrue(result["complete"])
            self.assertEqual(result["objects"], 1)
            self.assertEqual(result["logical_bytes"], 0)
            page = json.loads((Path(folder) / "page-00001.json").read_text(encoding="utf-8"))
            self.assertEqual(page["absent_or_virtual_folders"], 1)

    def test_native_duplicate_escape_and_budget_failure_remain_incomplete(self):
        for entries, budget in [([self.native_entry()] * 2, 10),
                                ([self.native_entry("../other")], 10),
                                ([self.native_entry("a"), self.native_entry("b")], 1)]:
            with tempfile.TemporaryDirectory() as folder:
                result = m.mc_inventory(Fake(), PREFIX, Path(folder), max_pages=1, page_size=budget,
                                        runner=self.native_runner(entries))
                self.assertFalse(result["complete"])
                self.assertEqual(result["pages"], 0)
                self.assertFalse((Path(folder) / "page-00001.json").exists())

    def test_native_failure_does_not_persist_client_error_output(self):
        entries = [dict(status="error", message="sensitive-diagnostic")]
        with tempfile.TemporaryDirectory() as folder:
            result = m.mc_inventory(Fake(), PREFIX, Path(folder),
                                    runner=self.native_runner(entries, returncode=1))
            self.assertFalse(result["complete"])
            for path in Path(folder).glob("*.json"):
                self.assertNotIn("sensitive-diagnostic", path.read_text(encoding="utf-8"))

    def test_native_timeout_can_be_retried_without_counting_partial_output(self):
        def timeout(*args, **kwargs):
            raise subprocess.TimeoutExpired(["mc"], 1, output=b"partial-private-output")
        with tempfile.TemporaryDirectory() as folder:
            first = m.mc_inventory(Fake(), PREFIX, Path(folder), runner=timeout)
            self.assertFalse(first["complete"])
            self.assertEqual(first["objects"], 0)
            second = m.mc_inventory(Fake(), PREFIX, Path(folder), runner=self.native_runner([self.native_entry()]))
            self.assertTrue(second["complete"])
            self.assertEqual(second["attempts"], 2)


if __name__ == "__main__":
    unittest.main()
