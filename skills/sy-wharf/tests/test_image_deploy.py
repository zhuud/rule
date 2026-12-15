import json
import re
import urllib.error

from test_reads import COMMIT, DIGEST, PRIVATE, TARGET_YAML, Harness
from test_writes import build_row

SCHEMA_DIR = __import__("pathlib").Path(__file__).resolve().parents[1] / "schema"


def target_row(instance="test-rpc", can=True, tag="master-aaaa", workflows=(), managed=True):
    return {"instance": instance, "env": {"name": "test", "label": "测试"}, "cluster": {"cluster": "test"}, "ns": "go-rpc", "workload": "Deployment",
            "can_deploy": can, "yaml": TARGET_YAML.replace("master-old", tag) if managed else TARGET_YAML, "last_deploy": {"deploy_id": 1}, "prefer_branches": [],
            "images": [{"container": "go-rpc", "image": "registry.example.invalid/grp/repo:" + tag, "image_tag": tag if managed else "_ignore"},
                       {"container": "init", "image": "busybox", "image_tag": "_ignore"}],
            "workorders": list(workflows), "artifact": PRIVATE}


def provider(name, component="", required=True):
    return {"name": name, "label": name, "required": required, "component": component, "options": {}}


def validate(result, name):
    """Minimal JSON-Schema check (type/required/enum/const/pattern) so the tests need no third-party validator."""
    spec = json.loads((SCHEMA_DIR / name).read_text())
    def check(value, schema, path):
        if "const" in schema and not (path == "/ok" and value is False):
            assert value == schema["const"], path
        if "enum" in schema:
            assert value in schema["enum"], (path, value)
        if "type" in schema:
            kinds = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
            ok = {"object": isinstance(value, dict), "array": isinstance(value, list), "string": isinstance(value, str),
                  "integer": isinstance(value, int) and not isinstance(value, bool), "boolean": isinstance(value, bool),
                  "null": value is None}
            assert any(ok[k] for k in kinds), (path, value)
        if "pattern" in schema and isinstance(value, str):
            assert re.search(schema["pattern"], value), (path, value)
        if isinstance(value, dict) and schema.get("properties"):
            for key in schema.get("required", []):
                assert key in value, (path, key)
            for key, sub in schema["properties"].items():
                if key in value:
                    check(value[key], sub, path + "/" + key)
            if schema.get("additionalProperties") is False:
                assert set(value) <= set(schema["properties"]), (path, set(value) - set(schema["properties"]))
        if isinstance(value, list) and "items" in schema:
            for i, item in enumerate(value):
                check(item, schema["items"], path + "/" + str(i))
    check(result, spec, "")
    return True


class ImageDeploy(Harness):
    def args(self, *argv):
        from sy_wharf.cli import parser
        return parser().parse_args(list(argv))

    def setUp(self):
        super().setUp()
        self.wharf.builds = [build_row()]
        self.wharf.targets = [target_row()]

    def base(self, *more):
        return self.image_args("test", "test-rpc", *more)

    def image_args(self, env, instance, *more):
        return ["image-deploy", "--business", "qzy", "--app", "app", "--env", env, "--instance", instance, "--build-id", "180287",
                "--remark", "部署构建版本", *more]

    def run_execute(self, argv):
        from sy_wharf.cli import execute_once, dispatch
        args = self.args(*argv)
        with self.session() as api:
            return execute_once(api, args, lambda frozen: dispatch(api, frozen))

    def test_preview_zero_side_effects_schema_and_pre_prod_needs_pm_issue(self):
        r = self.invoke(*self.base())
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)
        self.assertEqual((out["code"], out["outcome"], out["plan"]["eligible"]), ("WHARF_IMAGE_DEPLOY_PREVIEWED", "not_submitted", True))
        self.assertEqual((out["plan"]["image"]["id"], out["plan"]["image"]["hash"]), (9001, DIGEST))
        self.assertEqual((out["plan"]["targets"][0]["container"], out["plan"]["targets"][0]["immediate"]), ("go-rpc", True))
        self.assertEqual(self.wharf.posts, [])
        self.assertNotIn(PRIVATE, r.stdout)
        validate(out, "image-deploy.schema.json")
        self.wharf.targets.append(target_row(instance="prod-rpc", tag="master-aaaa"))
        self.wharf.targets[-1]["env"]["name"] = "prod"
        prod = json.loads(self.invoke(*self.image_args("prod", "prod-rpc")).stdout)
        self.assertEqual((prod["plan"]["eligible"], prod["plan"]["reasons"]), (False, ["pre_and_prod_require_an_approved_pm_issue"]))
        # 参考 image_deploy.go:282-304：环境不做白名单，带已过审 PM 事项的 pre 可以预览为可执行。
        self.wharf.targets.append(target_row(instance="pre-rpc", tag="master-aaaa"))
        self.wharf.targets[-1]["env"]["name"] = "pre"
        self.wharf.issues = [{"id": 88, "code": "SY-P-2026", "summary": "示例"}]
        pre = json.loads(self.invoke(*self.image_args("pre", "pre-rpc", "--pm-issue", "88")).stdout)
        self.assertEqual((pre["plan"]["eligible"], pre["plan"]["pm_issues"]), (True, [{"id": 88, "code": "SY-P-2026", "summary": "示例"}]))

    def test_execute_submits_once_reads_back_and_replays_receipt(self):
        preview = json.loads(self.invoke(*self.base()).stdout)
        argv = self.base("--execute", "--plan", preview["plan"]["plan_id"], "--idempotency-key", "k-img")
        r = self.invoke(*argv)
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)
        self.assertEqual((out["code"], out["outcome"], out["verified"], out["steps"][0]["deployment_submitted"]),
                         ("WHARF_IMAGE_DEPLOY_SUBMITTED", "succeeded", True, True))
        path, body = self.wharf.posts[0]
        self.assertEqual(path, "/api/dev/image/deploy")
        inst = body["instances"][0]
        self.assertEqual(inst["images"]["go-rpc"], {"image_id": 9001, "image": "registry.example.invalid/grp/repo:master-aaaa"})
        # 未变更镜像显式 image_id: null（image_deploy.go:329-337）
        self.assertEqual(inst["images"]["init"], {"image_id": None, "image": "busybox"})
        self.assertEqual((body["merged_workorder"], body["mp_id"], body["pm_issues"]), (None, None, []))
        self.assertEqual(json.loads(self.invoke(*argv).stdout), out)
        self.assertEqual(len(self.wharf.posts), 1)
        validate(out, "image-deploy.schema.json")

    def test_two_instances_second_rejected_is_partial(self):
        self.wharf.targets.append(target_row(instance="test-consumer", tag="master-aaaa"))
        preview = json.loads(self.invoke(*(self.base() + ["--instance", "test-consumer"])).stdout)
        self.assertEqual(len(preview["plan"]["targets"]), 2)
        self.assertEqual([t["target"]["instance"] for t in preview["plan"]["targets"]], ["test-consumer", "test-rpc"])
        calls = []
        def fail_post(path, body):
            calls.append(body["instances"][0]["instance"])
            return (403, {}) if len(calls) == 2 else (None, None)
        self.wharf.fail_post = fail_post
        r = self.invoke(*(self.base() + ["--instance", "test-consumer", "--execute", "--plan", preview["plan"]["plan_id"], "--idempotency-key", "k-partial"]))
        err = json.loads(r.stderr)
        self.assertEqual((r.returncode, err["code"], err["outcome"]), (1, "WHARF_IMAGE_DEPLOY_REJECTED", "partial"))
        self.assertEqual(calls, ["test-consumer", "test-rpc"])
        self.assertEqual([s["outcome"] for s in err["steps"]], ["succeeded", "rejected"])
        self.assertTrue(err["steps"][0]["submission_verified"])
        validate({k: v for k, v in err.items() if k != "message"}, "image-deploy.schema.json")
        self.assertEqual(len(self.wharf.posts), 2)

    def test_first_instance_rejected_stops_before_the_rest(self):
        self.wharf.targets.append(target_row(instance="aaa-consumer", tag="master-aaaa"))
        preview = json.loads(self.invoke(*(self.base() + ["--instance", "aaa-consumer"])).stdout)
        self.assertEqual(preview["plan"]["targets"][0]["target"]["instance"], "aaa-consumer")
        self.wharf.fail_post = lambda path, body: (403, {})
        r = self.invoke(*(self.base() + ["--instance", "aaa-consumer", "--execute", "--plan", preview["plan"]["plan_id"], "--idempotency-key", "k-first"]))
        err = json.loads(r.stderr)
        self.assertEqual((r.returncode, err["code"], err["outcome"], [s["outcome"] for s in err["steps"]]), (1, "WHARF_IMAGE_DEPLOY_REJECTED", "rejected", ["rejected", "not_submitted"]))
        self.assertEqual(len(self.wharf.posts), 1)

    def test_unknown_ack_and_readback_mismatch_are_unverified(self):
        preview = json.loads(self.invoke(*self.base()).stdout)
        self.wharf.fail_post = lambda path, body: ("network", None)
        r = self.invoke(*(self.base() + ["--execute", "--plan", preview["plan"]["plan_id"], "--idempotency-key", "k-unk"]))
        self.assertEqual((json.loads(r.stderr)["code"], json.loads(r.stderr)["steps"][0]["outcome"]), ("WHARF_IMAGE_DEPLOY_UNCERTAIN", "unknown"))
        again = self.invoke(*(self.base() + ["--execute", "--plan", preview["plan"]["plan_id"], "--idempotency-key", "k-unk"]))
        self.assertEqual(json.loads(again.stderr)["code"], "RECONCILE_REQUIRED")
        self.wharf.fail_post = None
        original_ack = self.wharf.ack
        def drifted(path, body):
            ack = original_ack(path, body)
            self.wharf.deploy_records[next(iter(ack["instances"].values()))["deploy_id"]]["ns"] = "other-ns"
            return ack
        self.wharf.ack = drifted
        r = self.invoke(*(self.base() + ["--execute", "--plan", preview["plan"]["plan_id"], "--idempotency-key", "k-unv"]))
        err = json.loads(r.stderr)
        self.assertEqual((r.returncode, err["code"], err["outcome"], err["steps"][0]["outcome"]), (1, "WHARF_IMAGE_DEPLOY_UNVERIFIED", "succeeded", "succeeded"))
        self.assertEqual((err["steps"][0]["submission_verified"], err["steps"][0]["deploy_id"] > 0), (False, True))
        self.assertNotIn(PRIVATE, r.stderr)

    def test_workflow_requires_explicit_template_and_providers(self):
        flow = {"wid": 77, "name": "测试发布", "remark": "", "providers": [provider("qa", "appMember"), provider("reason", "input", required=False)]}
        self.wharf.targets = [target_row(workflows=[flow])]
        out = json.loads(self.invoke(*self.base()).stdout)
        self.assertFalse(out["plan"]["eligible"])
        self.assertIn("test-rpc:select_an_available_workflow_explicitly", out["plan"]["reasons"])
        out = json.loads(self.invoke(*(self.base() + ["--workorder-template", "77"])).stdout)
        self.assertFalse(out["plan"]["eligible"])
        self.assertIn("test-rpc:missing_required_provider_qa", out["plan"]["reasons"])
        out = json.loads(self.invoke(*(self.base() + ["--workorder-template", "77", "--provider", "qa=10001", "--provider", "reason=上线"])).stdout)
        self.assertTrue(out["plan"]["eligible"])
        self.assertEqual(out["plan"]["targets"][0]["providers"], {"qa": "10001", "reason": "上线"})

    def test_image_tag_mismatch_and_unmanaged_container_block(self):
        self.wharf.targets = [target_row(tag="master-old")]
        out = json.loads(self.invoke(*self.base()).stdout)
        self.assertIn("test-rpc:select_one_managed_container_with_matching_image_tag", out["plan"]["reasons"])
        self.wharf.targets = [target_row(can=False)]
        out = json.loads(self.invoke(*self.base()).stdout)
        self.assertIn("test-rpc:server_disallows_deployment", out["plan"]["reasons"])
        self.assertEqual(self.wharf.posts, [])

    def test_targets_and_issues_reads(self):
        out = json.loads(self.invoke("instance-targets", "--business", "qzy", "--app", "app", "--env", "test").stdout)
        self.assertEqual((out["code"], out["targets"][0]["containers"][0]["startup"]), ("WHARF_INSTANCE_TARGETS_FETCHED", {"role_hint": "default_entry", "source": "command", "executable": "sy-app", "entry": "default"}))
        self.assertNotIn(PRIVATE, json.dumps(out))
        self.wharf.issues = [{"id": 12345, "code": "SY-P-2026", "summary": "示例"}]
        out = json.loads(self.invoke("deploy-issues", "--keyword", "SY-P-2026").stdout)
        self.assertEqual(out["issues"], [{"id": 12345, "code": "SY-P-2026", "summary": "示例"}])
        out = json.loads(self.invoke("deploy-issues", "--id", "12345").stdout)
        self.assertEqual(self.wharf.gets[-1][1]["ids[]"], "12345")
        self.invoke("deploy-issues", "--keyword", "SY-P-2026", "--id", "12345")
        self.assertEqual((self.wharf.gets[-1][1]["keyword"], self.wharf.gets[-1][1]["ids[]"]), ("SY-P-2026", "12345"))
        r = self.invoke("deploy-issues")
        self.assertEqual((r.returncode, json.loads(r.stderr)["code"]), (2, "INVALID_INPUT"))

    def test_identity_guard_blocks_send_when_app_user_changes(self):
        preview = json.loads(self.invoke(*self.base()).stdout)
        from sy_wharf.cli import execute_once, dispatch
        from sy_wharf.common import WharfError
        args = self.args(*(self.base() + ["--execute", "--plan", preview["plan"]["plan_id"], "--idempotency-key", "k-id"]))
        with self.session() as api:
            original = api.me
            switched = []
            def switched_me(*_args, **_kwargs):
                user = original()
                if switched:
                    return "someone-else"
                return user
            api.me = switched_me
            real_post = api.post
            def guard(path, body):
                switched.append(1)
                api.me = switched_me
                return real_post(path, body)
            api.post = guard
            with self.assertRaises(WharfError) as err:
                execute_once(api, args, lambda frozen: dispatch(api, frozen))
        self.assertEqual((err.exception.code, err.exception.details["steps"][0]["outcome"]), ("IDENTITY_MISMATCH", "not_submitted"))
        self.assertEqual(self.wharf.posts, [])


class Cli(Harness):
    def test_help_and_no_implicit_login(self):
        self.assertEqual(self.invoke("--help").returncode, 0)
        bad = self.invoke("status", "--secret-fixture")
        self.assertEqual((bad.returncode, bad.stdout, json.loads(bad.stderr)["code"]), (2, "", "INVALID_INPUT"))
        self.assertNotIn("secret-fixture", bad.stderr)
        r = self.invoke("locate", "--repo", ".", "--git-url", "x", "--keyword", "y")
        self.assertEqual((r.returncode, json.loads(r.stderr)["code"]), (2, "INVALID_INPUT"))
        self.assertEqual(self.invoke("workorder-approve", "--workorder", "19792", "--node", "1", "--decision", "approve", "--comment", "x", "--idempotency-key", "k").returncode, 2)

    def test_pod_terminal_without_tty_is_unsupported(self):
        r = self.invoke("pod-terminal", "--business", "qzy", "--app", "app", "--instance", "test-rpc", "--pod", "x", "--container", "go-rpc")
        self.assertEqual((r.returncode, r.stdout, json.loads(r.stderr)["code"]), (4, "", "UNSUPPORTED"))
        self.assertEqual(self.wharf.gets, [])

    def test_write_outputs_validate_against_schemas(self):
        self.wharf.builds = [build_row()]
        self.wharf.build_steps = {"status": 3, "phase": "succeeded", "started_at": 1, "finished_at": 3, "timelines": [{"name": "build", "status": 3, "started_at": 1, "finished_at": 3}]}
        out = json.loads(self.invoke("build-create", "--business", "qzy", "--app", "app", "--branch", "master", "--pipeline", "457", "--remark", "构建 master").stdout)
        validate(out, "build-create.schema.json")
        self.wharf.workorders[19792] = __import__("test_writes").workorder()
        out = json.loads(self.invoke("workorder-approve", "--workorder", "19792", "--node", "1", "--decision", "approve", "--comment", "同意").stdout)
        validate(out, "workorder-approve.schema.json")
        self.wharf.deploy_records[430042] = {"deploy_id": 430042, "workorder_id": 19792, "instance": "test-rpc", "status": 20, "env": {"name": "test"}, "ns": "go-rpc",
                                             "cluster": {"name": "测试集群"}, "version": {"branch": "master", "commit_id": COMMIT, "tag": ""}}
        out = json.loads(self.invoke("workorder-deploy", "--workorder", "19792").stdout)
        validate(out, "workorder-deploy.schema.json")
        out = json.loads(self.invoke("build-status", "--business", "qzy", "--app", "app", "--build-id", "180287").stdout)
        validate(out, "build-status.schema.json")