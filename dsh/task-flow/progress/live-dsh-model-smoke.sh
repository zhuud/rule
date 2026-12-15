#!/usr/bin/env bash
set -euo pipefail
umask 077
plugin=$(cd "$(dirname "$0")/.." && pwd -P)
resources='/Applications/DeepSeek Harness.app/Contents/Resources'
dsh="$resources/runtime/cli/bin/dsh"
docker_app='/Applications/Docker.app/Contents/Resources'
compose="$docker_app/cli-plugins/docker-compose"
docker="$docker_app/bin/docker"
mac_path='/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin'
docker_socket="unix://$HOME/.docker/run/docker.sock"
network_guard='(version 1) (allow default) (deny network-outbound) (allow network-outbound (remote ip "localhost:*"))'
state=$(mktemp -d /private/tmp/tf-model-smoke.XXXXXXXX)
project="tf-model-$(basename "$state" | cut -d. -f2 | tr '[:upper:]' '[:lower:]')"
work="$state/work"
evidence="$state/evidence"
mkdir -p "$evidence" "$work"/{active,inactive,workspace,tmp,fixture,docker}
printf 'Evidence %s\n' "$evidence"
password=$(openssl rand -hex 20)
read -r pgport webport idleport < <(python3 - <<'PY'
import socket
with socket.socket() as pg, socket.socket() as web, socket.socket() as idle:
    for s in (pg, web, idle): s.bind(('127.0.0.1', 0))
    print(*(s.getsockname()[1] for s in (pg, web, idle)))
PY
)
for port in "$pgport" "$webport" "$idleport"; do
  [[ $port != 56179 && $port != 55440 ]]
done
printf 'project=%s postgres=%s active=%s inactive=%s\n' "$project" "$pgport" "$webport" "$idleport" > "$evidence/resources.txt"
active_pid='' inactive_pid='' compose_started=0
owned_resources() {
  local kind=$1
  shift
  docker_test "$kind" ls "$@" -q --filter "label=com.docker.compose.project=$project"
}
compose_test() (
  exec env -i PATH="$mac_path" DOCKER_HOST="$docker_socket" DOCKER_CONFIG="$work/docker" \
    TASK_FLOW_PG_PORT="$pgport" TASK_FLOW_PG_PASSWORD="$password" \
    "$compose" -p "$project" -f "$plugin/docker/compose.yml" "$@"
)
docker_test() (
  exec env -i PATH="$mac_path" DOCKER_HOST="$docker_socket" DOCKER_CONFIG="$work/docker" "$docker" "$@"
)
owned_host() {
  local this_pid=$1 this_profile=$2 this_port=$3 command listener
  command=$(ps -ww -p "$this_pid" -o command=) || return 1
  listener=$(lsof -nP -sTCP:LISTEN -tiTCP:"$this_port" || :)
  [[ $command == *"$resources/app.asar/dsh/node_modules/@deepseek-ai/dsh-desktop-host/lib/cli.js $this_profile --no-open --host 127.0.0.1 --port $this_port" &&
     ( -z $listener || $listener == "$this_pid" ) ]]
}
cleanup() {
  local code=$? bad=0 name pid profile port ids cmd
  trap - EXIT
  set +e
  exec 3> "$evidence/cleanup.txt"
  for name in active inactive; do
    if [[ $name == active ]]; then pid=$active_pid; profile="$project"; port=$webport
    else pid=$inactive_pid; profile="$project-idle"; port=$idleport; fi
    if [[ -n $pid ]] && kill -0 "$pid" 2>/dev/null; then
      if owned_host "$pid" "$profile" "$port"; then
        kill -TERM "$pid"
        for _ in {1..30}; do
          if ! kill -0 "$pid" 2>/dev/null; then break; fi
          sleep .2
        done
        if owned_host "$pid" "$profile" "$port"; then kill -KILL "$pid"; fi
        wait "$pid" 2>/dev/null
      else
        printf '%s pid %s identity mismatch\n' "$name" "$pid" >&3
        bad=1
      fi
    fi
    if [[ -n $pid ]] && kill -0 "$pid" 2>/dev/null; then bad=1; fi
    printf '%s pid %s stopped=%s\n' "$name" "${pid:-none}" "$(if [[ -n $pid ]] && kill -0 "$pid" 2>/dev/null; then echo no; else echo yes; fi)" >&3
  done
  if (( compose_started )); then
    for cmd in container network volume; do
      if [[ $cmd == container ]]; then ids=$(owned_resources "$cmd" -a) || bad=1
      else ids=$(owned_resources "$cmd") || bad=1; fi
      for id in $ids; do
        if [[ $cmd == container ]]; then label=$(docker_test container inspect -f '{{index .Config.Labels "com.docker.compose.project"}}' "$id")
        else label=$(docker_test "$cmd" inspect -f '{{index .Labels "com.docker.compose.project"}}' "$id"); fi
        [[ $label == "$project" ]] || bad=1
      done
    done
    if (( ! bad )); then compose_test down --volumes > "$work/compose-down.log" 2>&1 || bad=1; fi
    for cmd in container network volume; do
      if [[ $cmd == container ]]; then ids=$(owned_resources "$cmd" -a) || bad=1
      else ids=$(owned_resources "$cmd") || bad=1; fi
      [[ -z $ids ]] || bad=1
      printf '%s remaining=%s\n' "$cmd" "$(printf '%s\n' "$ids" | grep -c .)" >&3
    done
  fi
  for port in "$pgport" "$webport" "$idleport"; do
    ids=$(lsof -nP -sTCP:LISTEN -tiTCP:"$port")
    [[ -z $ids ]] || bad=1
    printf 'port %s listeners=%s\n' "$port" "$(printf '%s\n' "$ids" | grep -c .)" >&3
  done
  # Copy selected diagnostics with launch links and the disposable DB password scrubbed.
  TF_SMOKE_SECRET="$password" python3 - "$work" "$evidence" <<'PY'
from pathlib import Path
import os, re, sys
work, evidence = map(Path, sys.argv[1:])
for name in ('active.log','inactive.log','compose-up.log','compose-down.log','active-setup.log','inactive-setup.log'):
    path = work / name
    if not path.exists(): continue
    text = path.read_text(errors='replace').replace(os.environ['TF_SMOKE_SECRET'], '[redacted]')
    text = re.sub(r'([?&]token=)[^\s"\x27<>]+', r'\1[redacted]', text)
    if name.startswith(('active', 'inactive')) and not name.endswith('setup.log'):
        text = '\n'.join(line for line in text.splitlines() if re.search(
            r'TF_MODEL_|local-task-flow|task-flow:|Error|error|failed|denied|pending', line, re.I))
    (evidence / name).write_text(text.rstrip() + '\n')
PY
  if [[ -d $work && ! -L $work && $(cd "$work" && pwd -P) == "$state/work" ]] && (( ! bad )); then
    rm -rf -- "$work" && printf 'owned work removed\n' >&3 || bad=1
  fi
  cat "$evidence/cleanup.txt" >&2
  (( bad == 0 )) || exit 1
  exit "$code"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

cat > "$work/fixture/package.json" <<'JSON'
{"name":"@local/tf-model-smoke","version":"0.0.1","private":true,"type":"module","exports":{".":"./index.js","./package.json":"./package.json"},"dsh":{"bundle":{"patch":"./cordis.patch.yml"}}}
JSON
cat > "$work/fixture/cordis.patch.yml" <<'YAML'
- insert:
    - id: tf-model-smoke
      name: '@local/tf-model-smoke'
YAML
cat > "$work/fixture/index.js" <<'JS'
import assert from 'node:assert/strict';
import { join } from 'node:path';
import { appendFileSync, existsSync, readFileSync } from 'node:fs';
import { setTimeout as delay } from 'node:timers/promises';

export const inject = ['llm', 'agentDefaultModel', 'sessionController', 'agents', 'tools'];
const provider = 'tf-fixture';
const model = 'tf-fixture-model';
const route = { provider, model };
const modelInfo = { provider, id: model, name: model, contextWindow: 64000, maxOutputTokens: 512 };
const { LlmAdapter } = await import(process.env.TF_MODEL_LLM_PACKAGE);
const label = process.env.TF_MODEL_HOST;
const probeAt = process.env.TF_MODEL_CONTROL;
const toolNames = ['task_flow_ask', 'task_flow_report', 'task_flow_request_delivery'];
const report = { kind: 'progress', text: 'TF_MODEL_SMOKE_PASS' };
const ask = { kind: 'question', question: 'TF_MODEL_SMOKE_QUESTION' };
const rejected = { kind: 'progress', text: 'TF_MODEL_SMOKE_MUST_NOT_WRITE' };
const fields = (names) => [...names].filter((name) => name.startsWith('task_flow_')).sort();
const emit = (event, value) => {
  console.log('TF_MODEL_' + event, JSON.stringify(value));
  appendFileSync(join(probeAt, label + '.jsonl'), JSON.stringify({ event, ...value }) + '\n');
};

export function apply(ctx) {
  let steps = 0;
  let lastCallId;
  let unrelatedTools;
  const unrelatedPrompt = 'TF_MODEL_SMOKE_UNRELATED_' + label;
  class FixtureAdapter extends LlmAdapter {
    async listModels() { return [modelInfo]; }
    async resolveModel() { return modelInfo; }
    async *stream(options) {
      const names = (options.tools ?? []).map((tool) => tool.name);
      const messages = options.messages ?? [];
      const seen = fields(names);
      const unrelated = messages.some((message) => message.role === 'user' && JSON.stringify(message.content).includes(unrelatedPrompt));
      const lastUser = messages.findLast((message) => message.role === 'user' && /TF_PLAIN_(FIRST|WAIT)/.test(JSON.stringify(message.content)));
      const plain = /TF_PLAIN_(FIRST|WAIT)/.exec(JSON.stringify(lastUser?.content ?? ''))?.[1];
      if (plain) {
        assert.deepEqual(seen, [], 'ordinary card must not admit flow tools');
        emit('PLAIN_MODEL', { phase: plain });
        if (plain === 'WAIT') {
          assert.ok(options.signal, 'native model stream has an abort signal');
          await delay(15000, undefined, { signal: options.signal });
        }
        yield { type: 'block-end', index: 0, block: { type: 'text', text: 'TF_PLAIN_' + plain + '_RESULT' } };
        yield { type: 'finish', reason: { kind: 'stop' } };
        return;
      }
      if (unrelated) {
        unrelatedTools = seen;
        emit('UNRELATED_MODEL', { taskFlowTools: seen });
      } else if (label === 'active') {
        const step = ++steps;
        const ptc = names.includes('run_code');
        const results = messages.filter((m) => m.role === 'tool' || m.role === 'toolResult').map((m) => JSON.stringify(m.content));
        emit('REQUEST', { step, route, taskFlowTools: seen, ptc, roles: [...new Set(messages.map((m) => m.role))] });
        if (results.length) emit('RESULTS', { step, results: results.slice(-2).map((s) => s.slice(0, 720)) });
        if (step <= 2 && (ptc || seen.length)) {
          const [name, data] = step === 1 ? ['task_flow_report', report] : ['task_flow_ask', ask];
          lastCallId = 'tf-smoke-call-' + step;
          const ptcCall = 'const result = await tools.' + name + '(' + JSON.stringify(data) + '); console.log(result);';
          const block = {
            type: 'tool-call', id: lastCallId, name: ptc ? 'run_code' : name,
            arguments: JSON.stringify(ptc ? { code: ptcCall, description: 'Run synthetic task flow tool' } : data),
          };
          emit('CALL', { step, name, transport: block.name, id: block.id });
          yield { type: 'block-end', index: 0, block };
          yield { type: 'finish', reason: { kind: 'tool-calls' } };
          return;
        }
      }
      yield { type: 'block-end', index: 0, block: { type: 'text', text: 'TF_MODEL_SMOKE_DONE' } };
      yield { type: 'finish', reason: { kind: 'stop' } };
    }
  }
  ctx.llm.registerAdapter([provider], new FixtureAdapter());

  async function rejection(def, exec, code) {
    try {
      await def.execute(rejected, exec);
      throw new Error('direct execute unexpectedly returned');
    } catch (error) {
      assert.equal(error.code, code);
      return { code: error.code, status: error.status };
    }
  }

  async function inspect(agent) {
    const def = ctx.tools.get('task_flow_report', agent);
    assert.ok(def, 'expected task_flow_report to be registered');
    const signal = AbortSignal.timeout(4000);
    const resolved = await ctx.tools.resolve({ agent, modelSelection: agent.model.current(), signal });
    try {
      return { def, raw: fields(ctx.tools.schemas(agent).map((s) => s.name)), admitted: fields(ctx.tools.schemas(agent, resolved).map((s) => s.name)) };
    } finally { resolved.dispose(); }
  }

  ctx.effect(async () => {
    try {
      await ctx.agentDefaultModel.saveSelection(route);
      for (let attempt = 0; attempt < 40; attempt++) {
        if (ctx.agentDefaultModel.currentSelection()?.provider === provider && ctx.tools.get('task_flow_report')) break;
        await delay(100);
      }
      assert.deepEqual(ctx.agentDefaultModel.currentSelection(), route);
      const healthMarker = join(probeAt, label + '-health.json');
      for (let attempt = 0; attempt < 75 && !existsSync(healthMarker); attempt++) await delay(200);
      assert.ok(existsSync(healthMarker), 'awaited verified host health before admission probe');
      const { sessionId } = await ctx.sessionController.create({ cwd: process.cwd() });
      const agent = ctx.agents.get(sessionId);
      assert.ok(agent);
      agent.model.select(route);
      const { def, raw, admitted } = await inspect(agent);
      assert.deepEqual(raw, toolNames);
      assert.deepEqual(admitted, []);
      const reject = await rejection(def, { agent, callId: 'tf-unrelated-direct-call', signal: AbortSignal.timeout(2000) }, label === 'active' ? 'attempt-binding-unavailable' : 'host-inactive');
      await ctx.sessionController.prompt({ sessionId, mode: 'queue', requestId: unrelatedPrompt,
        content: [{ type: 'text', text: unrelatedPrompt }] }, AbortSignal.timeout(5000));
      for (let attempt = 0; attempt < 35 && unrelatedTools === undefined; attempt++) await delay(100);
      assert.deepEqual(unrelatedTools, [], 'flow tools excluded from the unrelated model step');
      emit('READY', { host: label, sessionId, route, raw, admitted, reject });
      if (label !== 'active') return;
      for (let attempt = 0; attempt < 150; attempt++) {
        const marker = join(probeAt, 'settled');
        if (existsSync(marker)) {
          const managedId = readFileSync(marker, 'utf8').trim();
          const managed = ctx.agents.get(managedId);
          assert.ok(managed, 'managed Agent from execution ledger retained');
          const view = await inspect(managed);
          assert.deepEqual(view.admitted, []);
          assert.ok(lastCallId, 'real fake model issued a tool call');
          const reject = await rejection(view.def, { agent: managed, callId: lastCallId, signal: AbortSignal.timeout(2000) }, 'attempt-binding-unavailable');
          emit('SETTLED', { sessionId: managedId, lastCallId, admitted: view.admitted, reject });
          return;
        }
        await delay(200);
      }
    } catch (error) {
      emit('ERROR', { message: String(error), where: error.stack?.split('\n').slice(1, 4) });
    }
  }, 'task-flow smoke observer');
}
JS

dsh_test() {
  local label=$1 dispatcher=$2
  shift 2
  cd "$work/workspace"
  exec env -i PATH="$mac_path" HOME="$work/$label" USER="$(id -un)" LOGNAME="$(id -un)" \
    TMPDIR="$work/tmp" DSH_HOME="$work/$label/dsh" TF_MODEL_HOST="$label" TF_MODEL_CONTROL="$evidence" \
    TF_MODEL_LLM_PACKAGE="$resources/app.asar/dsh/node_modules/@deepseek-ai/dsh-llm/lib/index.js" \
    TASK_FLOW_PG_HOST=127.0.0.1 TASK_FLOW_PG_PORT="$pgport" TASK_FLOW_PG_PASSWORD="$password" \
    TASK_FLOW_DISPATCHER="$dispatcher" TASK_FLOW_TICK_MS=250 TASK_FLOW_WORKSPACE_ROOT="$work/workspace" \
    TASK_FLOW_LOG_DIR="$work/$label/logs" /usr/bin/sandbox-exec -p "$network_guard" "$dsh" "$@"
}
setup_host() {
  local label=$1 dispatcher=$2 profile=$3
  (
    ( dsh_test "$label" "$dispatcher" "$profile" --from-default-profile web --dump-config ) > "$work/$label-template.yml"
    ( dsh_test "$label" "$dispatcher" plugin --profile "$profile" add --offline "link:$plugin" "link:$work/fixture" )
  ) > "$work/$label-setup.log" 2>&1
}
origin_for() { printf 'http://127.0.0.1:%s' "$1"; }
http() {
  local port=$1 uri=$2 origin
  shift 2
  origin=$(origin_for "$port")
  curl -sS --noproxy '*' --fail-with-body --max-time 4 -H "Origin: $origin" "$@" "$origin/api/task-flow/v1/$uri"
}
post() {
  local uri=$1 data=$2
  shift 2
  http "$webport" "$uri" -H 'Content-Type: application/json' --data-binary "$data" "$@"
}
wait_ready() {
  local label=$1 port=$2 mode=$3 pid=$4
  local output="$work/$label-health.pending"
  for _ in {1..55}; do
    if ! kill -0 "$pid" 2>/dev/null; then break; fi
    if http "$port" health > "$output" 2>/dev/null &&
      python3 - "$mode" "$pid" "$output" <<'HEALTH'
import json, sys
mode, pid, filename = sys.argv[1:]
with open(filename) as f:
    health = json.load(f)
sys.exit(not (health['host']['pid'] == int(pid) and health['db']['ok'] and health['dispatcher']['active'] == (mode == 'active')))
HEALTH
    then
      mv "$output" "$evidence/$label-health.json"
      break
    fi
    sleep .2
  done
  if [[ -f $evidence/$label-health.json ]]; then
    for _ in {1..55}; do
      if grep -q '"event":"READY"' "$evidence/$label.jsonl" 2>/dev/null; then return; fi
      if grep -q '"event":"ERROR"' "$evidence/$label.jsonl" 2>/dev/null || ! kill -0 "$pid" 2>/dev/null; then break; fi
      sleep .2
    done
  fi
  printf 'Host %s did not reach smoke readiness\n' "$label" >&2
  return 1
}
psql_test() { compose_test exec -T postgres psql -XqAt -v ON_ERROR_STOP=1 -U taskflow -d taskflow "$@"; }
json_value() {
  python3 -c 'import functools,json,sys; print(functools.reduce(lambda x,k: x[int(k)] if isinstance(x,list) else x[k], sys.argv[1:], json.load(sys.stdin)))' "$@"
}

( dsh_test active 0 --version ) > "$evidence/dsh-version.txt"
[[ -z $(owned_resources container -a) && -z $(owned_resources network) && -z $(owned_resources volume) ]]
for port in "$pgport" "$webport" "$idleport"; do
  [[ -z $(lsof -nP -sTCP:LISTEN -tiTCP:"$port" || :) ]]
done
docker_test image inspect postgres:18 -f '{{.Id}}' >/dev/null
env -i PATH="$mac_path" HOME="$work/active" git -C "$work/workspace" init -q
compose_started=1
compose_test up -d --pull never --wait --wait-timeout 15 > "$work/compose-up.log" 2>&1
setup_host active 1 "$project"
setup_host inactive 0 "$project-idle"
( dsh_test active 1 "$project" --no-open --host 127.0.0.1 --port "$webport" ) > "$work/active.log" 2>&1 &
active_pid=$!
wait_ready active "$webport" active "$active_pid"
( dsh_test inactive 0 "$project-idle" --no-open --host 127.0.0.1 --port "$idleport" ) > "$work/inactive.log" 2>&1 &
inactive_pid=$!
wait_ready inactive "$idleport" inactive "$inactive_pid"
psql_test -c 'select (select count(*) from tb_tf_work_item), (select count(*) from tb_tf_execution),
  (select count(*) from tb_tf_intent), (select count(*) from tb_tf_report), (select count(*) from tb_tf_interaction)' \
  > "$evidence/after-unrelated-rejections.txt"
grep -qx '0|0|0|0|0' "$evidence/after-unrelated-rejections.txt"

python3 - "$work/workspace" > "$work/fixture-card.json" <<'PY'
import json,sys
print(json.dumps(dict(action='create', item=dict(title='TF live model fixture', description='Synthetic local smoke',
    prompt='TF_MODEL_SMOKE_FIXTURE', source=dict(kind='manual')), flow=dict(type='requirement'), plain=dict(workspacePath=sys.argv[1]))))
PY
post action "@$work/fixture-card.json" > "$evidence/card-create.json"
item=$(json_value item id < "$evidence/card-create.json")
version=$(json_value item version < "$evidence/card-create.json")
[[ $item =~ ^[0-9a-f-]{36}$ && $version =~ ^[0-9]+$ ]]
post action "{\"action\":\"run\",\"itemId\":\"$item\",\"expectedVersion\":$version}" \
  -H "Idempotency-Key: $(uuidgen)" > "$evidence/card-run.json"

ledger() {
  psql_test -c "select jsonb_build_object('item',w.uid,'state',w.run_state,'stage',w.stage,
    'attempt',e.attempt_no,'execution',e.uid,'executionStage',e.stage,'turn',e.turn,'status',e.status,
    'session',e.session_id,'finalReport',e.report,
    'questions',(select count(*) from tb_tf_interaction i where i.execution_id=e.id and i.resume_stage=e.stage
      and i.kind='question' and i.status='open' and i.question='TF_MODEL_SMOKE_QUESTION'),
    'reports',(select count(*) from tb_tf_report r where r.work_item_id=w.id),
    'validReports',(select count(*) from tb_tf_report r where r.execution_id=e.id and r.stage=e.stage
      and r.turn=e.turn and r.kind='progress' and r.payload->>'text'='TF_MODEL_SMOKE_PASS'),
    'rejectedReports',(select count(*) from tb_tf_report r where r.payload->>'text'='TF_MODEL_SMOKE_MUST_NOT_WRITE'),
    'sentRequestId',(select i.result->>'requestId' from tb_tf_intent i where i.execution_id=e.id and i.kind='session.send'))
    from tb_tf_work_item w join tb_tf_execution e on e.work_item_id=w.id where w.uid='$item'"
}
for _ in {1..55}; do
  ledger > "$evidence/ledger.json"
  if grep -Eq '"status": "(succeeded|failed|cancelled|superseded)"' "$evidence/ledger.json"; then break; fi
  sleep .3
done
http "$webport" "items/$item" > "$evidence/card-detail.json"
http "$webport" inbox > "$evidence/inbox.json"
python3 - "$evidence" <<'PY'
from pathlib import Path
import json, sys
out = Path(sys.argv[1]); row = json.loads((out/'ledger.json').read_text())
for k, v in dict(state='needs_input', stage='analyze', executionStage='analyze', attempt=1, turn=1,
                 status='succeeded', reports=1, validReports=1, questions=1, rejectedReports=0).items():
    assert row[k] == v, (k, row[k], v)
assert row['sentRequestId'] and row['session'], row
assert row['finalReport']['text'] == 'TF_MODEL_SMOKE_DONE', row
flow = json.loads((out/'card-detail.json').read_text())['flow']
inbox = json.loads((out/'inbox.json').read_text())['open']
report, = flow['reports']
question, = flow['interactions']
assert (report['executionId'], report['stage'], report['turn']) == (row['execution'], row['stage'], row['turn'])
assert any(i['id'] == question['id'] and i['question'] == 'TF_MODEL_SMOKE_QUESTION' for i in inbox)
def read_events(label):
    return [json.loads(line) for line in (out/(label + '.jsonl')).read_text().splitlines()]

events = read_events('active')
for host_events in (events, read_events('inactive')):
    projections = [e['taskFlowTools'] for e in host_events if e['event'] == 'UNRELATED_MODEL']
    assert projections and all(tools == [] for tools in projections), projections
assert [e['name'] for e in events if e['event'] == 'CALL'] == ['task_flow_report', 'task_flow_ask']
results = ' '.join(value for e in events if e['event'] == 'RESULTS' for value in e['results'])
assert report['id'] in results and question['id'] in results
(out/'settled').write_text(row['session'] + '\n')
print(json.dumps(row))
PY
for _ in {1..35}; do
  if grep -q '"event":"SETTLED"' "$evidence/active.jsonl"; then break; fi
  sleep .2
done
grep '"event":"SETTLED"' "$evidence/active.jsonl"
ledger > "$evidence/ledger-after-rejection.json"
cmp "$evidence/ledger.json" "$evidence/ledger-after-rejection.json"

python3 - "$work/workspace" > "$work/plain-card.json" <<'PY'
import json, sys
print(json.dumps(dict(action='create', item=dict(type='task', title='TF session reuse', description='',
    prompt='TF_PLAIN_FIRST', source=dict(kind='manual')), plain=dict(workspacePath=sys.argv[1], reuseSession=True))))
PY
post action "@$work/plain-card.json" > "$evidence/plain-create.json"
plain_item=$(json_value item id < "$evidence/plain-create.json")
plain_version=$(json_value item version < "$evidence/plain-create.json")
plain_detail() { http "$webport" "items/$plain_item"; }
plain_wait() {
  local target=$1 out=$2
  for _ in {1..65}; do
    plain_detail > "$out"
    if [[ $(json_value history executions 0 status < "$out" 2>/dev/null || true) == "$target" ]]; then return; fi
    sleep .2
  done
  echo "Ordinary card did not reach $target" >&2
  return 1
}
post action "{\"action\":\"run\",\"itemId\":\"$plain_item\",\"expectedVersion\":$plain_version}" \
  -H "Idempotency-Key: $(uuidgen)" > "$evidence/plain-run.json"
plain_wait succeeded "$evidence/plain-first.json"
plain_version=$(json_value item version < "$evidence/plain-first.json")
post action "{\"action\":\"continue\",\"itemId\":\"$plain_item\",\"expectedVersion\":$plain_version,\"prompt\":\"TF_PLAIN_WAIT\"}" \
  -H "Idempotency-Key: $(uuidgen)" > "$evidence/plain-continue.json"
for _ in {1..60}; do
  if grep -Fq '"event":"PLAIN_MODEL","phase":"WAIT"' "$evidence/active.jsonl"; then break; fi
  sleep .2
done
grep -Fq '"event":"PLAIN_MODEL","phase":"WAIT"' "$evidence/active.jsonl"
plain_version=$(plain_detail | json_value item version)
post action "{\"action\":\"cancel\",\"itemId\":\"$plain_item\",\"expectedVersion\":$plain_version}" > "$evidence/plain-cancel.json"
plain_wait cancelled "$evidence/plain-final.json"
python3 - "$evidence" <<'PY'
from pathlib import Path
import json,sys
p = Path(sys.argv[1]); runs = json.loads((p/'plain-final.json').read_text())['history']['executions']
assert [r['status'] for r in runs] == ['cancelled', 'succeeded']
assert runs[0]['sessionId'] == runs[1]['sessionId'] and runs[0]['sessionId']
assert runs[1]['report']['text'] == 'TF_PLAIN_FIRST_RESULT'
assert runs[0]['report']['reason'] == 'cancelled-by-user' and runs[0]['report']['text'] is None
print(json.dumps(dict(reusedSession=True, first=runs[1]['status'], second=runs[0]['status'], reason=runs[0]['report']['reason'])))
PY
