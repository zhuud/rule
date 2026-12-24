import json
import sys
import unittest
from pathlib import Path
from textwrap import indent

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sy_wharf import cli
from sy_wharf.common import WharfError

from sy_wharf.client import Yaml

REMARK = "豌豆卡上下架"
POD = """initContainers:
- name: prepare
  image: example/init:v1
  command:
  - /bin/true
containers:
- name: go-job
  command:
  - /usr/local/bin/sy-app
  - OldTask
  image: example/app:v1
  env:
  - name: DESCRIPTION
    value: OldTask
  volumeMounts:
  - name: data
    mountPath: /data
volumes:
- name: data
  hostPath:
    path: /data
"""
CRON = """kind: CronJob
spec:
  schedule: '*/1 * * * *'
  concurrencyPolicy: Forbid
  startingDeadlineSeconds: 90
  suspend: false
  jobTemplate:
    spec:
      template:
        spec:
""" + indent(POD, " " * 10)
DEPLOYMENT = """kind: Deployment
spec:
  template:
    spec:
""" + indent(POD, " " * 6)


class FakeWharf:
    origin = "https://wharf.sy.soyoung.com"

    def __init__(self, kind="cron", env="test"):
        self.source = f"{env}-{kind}-source"
        self.target = f"{env}-{kind}-example"
        self.env = env
        workload = "CronJob" if kind == "cron" else "Deployment"
        self.row = dict(instance=self.source, env={"name": env}, cluster={"cluster": "east"},
                        ns="go-web", workload=workload, status=11, version=None)
        self.rows = [self.row]
        self.config = CRON if kind == "cron" else DEPLOYMENT.replace(
            "- OldTask", "- consumer\n        - oldGroup" if kind == "consumer" else "- " + kind)
        self.kind = kind
        self.posts = []
        self.missing = False
        self.readbacks = 0

    def me(self, refresh=False):
        return "zhudi"

    def get(self, path, params):
        if path == "/api/dev/instance/list":
            page = params["page"]
            return dict(page=page, pagesize=1, total=len(self.rows), data=self.rows[page-1:page])
        if path != "/api/dev/instance/info":
            raise AssertionError(path)
        name = params["instance"]
        if name == self.source:
            return {"instance": dict(self.row, tpl={"id": 6}, remark="参考任务", yaml=self.config)}
        if name != self.target or not self.posts:
            raise AssertionError(name)
        self.readbacks += 1
        if self.missing:
            return {}
        body = self.posts[-1]
        return {"instance": dict(self.row, instance=name, tpl={"id": body["tpl_id"]},
                                 remark=body["remark"], yaml=body["yaml"])}

    def post(self, path, body):
        if path != "/api/dev/instance/create":
            raise AssertionError(path)
        self.posts.append(body.copy())
        return {}


class InstanceCreate(unittest.TestCase):
    def setUp(self):
        self.api = FakeWharf()

    def invoke(self, plan=None, timeout="3600", task="peaCardShelf", source=None, schedule=None):
        api = self.api
        argv = ["instance-create", "--business", "qzy", "--app", "prime-saas", "--env", api.env,
                "--instance", api.target, "--kind", api.kind, "--remark", REMARK]
        if api.kind in ("cron", "consumer"):
            argv.extend(["--task", task])
        if api.kind == "cron" and timeout is not None:
            argv.extend(["--timeout-seconds", timeout])
        if source:
            argv.extend(["--source", source])
        if schedule:
            argv.extend(["--schedule", schedule])
        if plan is not None:
            argv.extend(["--execute", "--plan", plan, "--idempotency-key", "abc"])
        result = cli.dispatch(self.api, cli.parser().parse_args(argv))
        self.assertRedacted(result)
        return result

    def assertRedacted(self, result):
        output = json.dumps(result)
        self.assertNotIn('"yaml":', output)
        self.assertNotIn("example/app:", output)

    def preview(self, **kwargs):
        result = self.invoke(**kwargs)
        self.assertEqual(self.api.posts, [])
        self.assertTrue(result["preview"])
        self.assertTrue(result["plan"]["plan_id"])
        return result["plan"]

    def assertRejected(self, **kwargs):
        try:
            result = self.invoke(**kwargs)
        except WharfError as exc:
            self.assertRedacted(str(exc))
        else:
            self.assertIs(result["plan"]["eligible"], False)
        self.assertEqual(self.api.posts, [])

    def create(self, expected, **kwargs):
        plan = self.preview(**kwargs)
        if self.api.kind == "cron":
            self.assertIs(plan["timeout_confirmation_required"], False)
        result = self.invoke(plan=plan["plan_id"], **kwargs)
        self.assertIs(result["verified"], True)
        self.assertEqual(self.api.readbacks, 1)
        self.assertEqual(len(self.api.posts), 1)
        body = self.api.posts[0].copy()
        self.assertEqual(Yaml(body.pop("yaml")).tree(), expected)
        self.assertEqual(body, dict(business="qzy", app="prime-saas", instance=self.api.target,
                                    env=self.api.env, cluster="east", ns="go-web", tpl_id=6, remark=REMARK))

    def test_removed_command(self):
        self.assertNotIn("cron-create", cli.parser().format_help())

    def test_default_timeout_needs_confirmation(self):
        plan = self.preview(timeout=None)
        self.assertEqual(plan["timeout_seconds"], 3600)
        self.assertIs(plan["timeout_confirmation_required"], True)
        self.assertRejected(plan=plan["plan_id"], timeout=None)

    def expected_cron(self, timeout=3600):
        expected = Yaml(self.api.config).tree()
        job = expected["spec"]["jobTemplate"]["spec"]
        job.update(backoffLimit=0, activeDeadlineSeconds=timeout)
        pod = job["template"]["spec"]
        pod["restartPolicy"] = "Never"
        pod["containers"][0]["command"][1] = "peaCardShelf"
        return expected

    def test_cron_sets_missing_restart_policy(self):
        self.create(self.expected_cron())

    def test_cron_disables_retries_and_preserves_init_env_and_volumes(self):
        init = indent("initContainers:\n- name: prepare\n  image: example/init:v1\n  command:\n"
                      "  - /bin/sh\n  - -c\n  - \"echo OldTask\\necho ready\"\n", " " * 10)
        original = indent(POD.split("\ncontainers:")[0] + "\n", " " * 10)
        self.api.config = CRON.replace(original, "          restartPolicy: OnFailure\n" + init)
        self.assertIn("restartPolicy: OnFailure", self.api.config)
        self.create(self.expected_cron())
        raw = self.api.posts[0]["yaml"]
        self.assertIn(init, raw)
        self.assertIn(indent(POD[POD.index("  env:"):], " " * 10), raw)

    def test_cron_override_existing_limits_and_schedule(self):
        self.api.config = CRON.replace("      template:",
                                       "      backoffLimit: 3\n      activeDeadlineSeconds: 60\n      template:")
        expected = self.expected_cron(timeout=7200)
        expected["spec"]["schedule"] = "*/5 * * * *"
        self.create(expected, source=self.api.source, schedule="*/5 * * * *", timeout="7200")

    def test_consumer_changes_only_group(self):
        self.api = FakeWharf("consumer", "prod")
        expected = Yaml(self.api.config).tree()
        expected["spec"]["template"]["spec"]["containers"][0]["command"][2] = "newGroup"
        self.create(expected, task="newGroup")

    def test_services_keep_original_commands(self):
        for kind in ("rpc", "web"):
            with self.subTest(kind=kind):
                self.api = FakeWharf(kind, "qa")
                self.create(Yaml(self.api.config).tree())

    def test_skip_ineligible_sources(self):
        self.api.rows[:0] = [dict(self.api.row, instance="test-cron-down", status=0),
                             dict(self.api.row, instance="prod-cron-other", env={"name": "prod"}),
                             dict(self.api.row, instance="test-web-other")]
        self.preview()

    def test_reject_cross_environment(self):
        self.api.row["env"] = {"name": "prod"}
        self.assertRejected(source=self.api.source)

    def test_reject_duplicate_on_second_page(self):
        self.api.rows.append(dict(self.api.row, instance=self.api.target))
        self.assertRejected()

    def test_reject_task_injection(self):
        self.assertRejected(task="peaCardShelf; echo injected")

    def test_reject_changed_source_image(self):
        plan = self.preview()["plan_id"]
        self.api.config = self.api.config.replace("app:v1", "app:v2")
        self.assertRejected(plan=plan)

    def test_missing_readback_never_verifies_or_reposts(self):
        plan = self.preview()["plan_id"]
        self.api.missing = True
        try:
            result = self.invoke(plan=plan)
        except WharfError as exc:
            self.assertRedacted(str(exc))
        else:
            self.assertIs(result["verified"], False)
        self.assertEqual(len(self.api.posts), 1)
        self.assertGreater(self.api.readbacks, 0)

class CronLimitUpgrade(unittest.TestCase):
    def test_same_image_test_only_and_exact_yaml(self):
        from sy_wharf.image_deploy import _cron_limits
        raw = CRON.replace("      template:", "      activeDeadlineSeconds: 275\n      backoffLimit: 1\n      template:")
        raw = raw.replace("          containers:", "          restartPolicy: Never\n          containers:").replace("image: example/app:v1", "image: example/app:v1\n            imageID: 7")
        snap = dict(yaml=raw, target=dict(environment="test", cluster="test", workload="CronJob"),
                    images={"go-job": "example/app:v1"})
        image = dict(id=7, image="example/app:v1")
        for key, value in (("environment", "prod"), ("cluster", "prod"), ("workload", "Deployment")):
            with self.assertRaises(WharfError):
                _cron_limits(dict(snap, target={**snap["target"], key: value}), 3600, image, "go-job")
        with self.assertRaises(WharfError):
            _cron_limits(snap, 3600, dict(image, id=9), "go-job")
        plan = _cron_limits(snap, 3600, image, "go-job")
        self.assertEqual(snap["yaml"], raw.replace("275", "3600").replace("backoffLimit: 1", "backoffLimit: 0"))
        self.assertEqual(plan["backoffLimit"], dict(before=1, after=0))

