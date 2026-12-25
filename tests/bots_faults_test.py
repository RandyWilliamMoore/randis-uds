import json, os, subprocess, sys, tempfile, threading, time
from datetime import datetime

ME = os.path.abspath(__file__)
HERE = os.path.dirname(os.path.dirname(ME))
sys.path.insert(0, HERE)
NOWIN = 0x08000000 if os.name == "nt" else 0

FAKE = r'''
import json, os, subprocess, sys, time
prompt = sys.stdin.read()
mode = os.environ.get("FAULT_MODE", "")
if mode == "orphan":
    subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], stdout=sys.stdout, creationflags=0x08000000 if os.name == "nt" else 0)
if mode == "hang":
    time.sleep(90)
if mode == "slow":
    time.sleep(3)
if mode == "touch":
    open(os.environ["FAKE_TOUCH"], "a").write("changed")
answer = "half an emoji \ud83d end" if mode == "surrogate" else json.dumps({"say": "ok", "types": [{"id": "scout"}, "scout"]}) if mode == "wizard" else "all fine"
print(answer if "text" in sys.argv else json.dumps({"result": answer, "usage": {"input_tokens": 1, "output_tokens": 1}}))
'''

if len(sys.argv) > 1 and sys.argv[1] == "_worker":
    import bots
    kind, who, n = sys.argv[2], sys.argv[3], int(sys.argv[4])
    while time.time() < float(sys.argv[5]):
        time.sleep(0.001)
    lost = 0
    for i in range(n):
        if kind == "post":
            bots.post(who, "note", f"{who}-{i} " + "x" * 200)
        else:
            bots.write_state("shared", **{who: i})
            lost += bots.read_state("shared").get(who) != i
    print(lost)
    sys.exit(0)

TOP = tempfile.mkdtemp(prefix="uds_bot_faults_")
FAKE_PY = os.path.join(TOP, "fake_claude.py")
with open(FAKE_PY, "w", encoding="utf-8") as f:
    f.write(FAKE)
os.environ.update(UDS_CLAUDE_CMD=json.dumps([sys.executable, FAKE_PY]), UDS_BOT_WORKSPACES=os.path.join(TOP, "ws"),
                  UDS_BOTS_FAKE_FREE_GB="8")
import bots, botfarm, chatlog, rounds

CHECKS = []
READS = os.path.join(TOP, "reads")
os.makedirs(READS)


def check(fn):
    CHECKS.append(fn)
    return fn


def fresh():
    d = tempfile.mkdtemp(dir=TOP)
    os.environ["UDS_BOTS_DIR"] = os.path.join(d, "bots")
    os.environ.pop("FAULT_MODE", None)
    return d


def put(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(text if isinstance(text, bytes) else text.encode("utf-8"))


def make(title="game", every=None):
    return bots.add_bot("Read the folder and report.", READS, "a tab", {"tab_title": title}, every)["name"]


def sleeper():
    return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], creationflags=NOWIN)


def workers(kind, names, n):
    start = str(time.time() + 1.5)
    ps = [subprocess.Popen([sys.executable, ME, "_worker", kind, w, str(n), start], stdout=subprocess.PIPE, text=True,
                           creationflags=NOWIN) for w in names]
    return [int((q.communicate(timeout=240)[0] or "-1").strip() or -1) for q in ps]


@check
def damaged_registry_is_kept():
    fresh(); make()
    put(bots.p("registry.json"), '{"bots": [{"name": "game_bot1", "job": "my li')
    try:
        make("other")
    except (OSError, ValueError):
        pass
    d = os.path.dirname(bots.p("registry.json"))
    kept = [f for f in os.listdir(d) if "registry" in f and b"my li" in open(os.path.join(d, f), "rb").read()]
    assert kept, "the damaged registry was overwritten and nothing of it was kept"


@check
def registry_busy_is_not_empty():
    fresh(); make(); make()
    real, state = open, {"n": 0}
    def busy(path, *a, **k):
        if str(path).endswith("registry.json") and state["n"] < 2:
            state["n"] += 1
            raise PermissionError(13, "in use")
        return real(path, *a, **k)
    bots.open = busy
    try:
        make()
    finally:
        del bots.open
    assert len(bots.load_registry()["bots"]) == 3, bots.load_registry()["bots"]


@check
def wrong_shape_json():
    fresh(); n = make()
    for f in (f"state/{n}.json", f"cards/{n}.json", "settings.json", "types.json", "procs.json", "PAUSED.json"):
        put(bots.p(f), "[]")
    put(bots.p("chats", "_all.wait.json"), "[1]")
    put(bots.p("usage.jsonl"), 'null\n5\n')
    put(bots.p("bus", datetime.now().strftime("%Y-%m-%d") + ".jsonl"), 'null\n{"from": "a", "kind": "result"}\n')
    bots.overview(); bots.locked_patterns(); bots.bot_types(); bots.duties(n); bots.scan_procs([]); bots.group_waiting()
    bots.usage(); bots.usage_rows()
    assert bots.record()["bots"]["a"]["runs"] == 1


@check
def bad_bytes_in_a_chat():
    fresh(); n = make()
    put(bots.p("chats", f"{n}.jsonl"), b'{"ts": "1", "who": "you", "text": "one"}\n\xff\xfe\xfa\n{"ts": "2", "who": "bot", "text": "two"}\n')
    assert [m["text"] for m in bots.chat_log(n)] == ["one", "two"]


@check
def message_after_a_torn_line():
    fresh(); n = make()
    put(bots.p("chats", f"{n}.jsonl"), '{"ts": "1", "who": "you", "text": "one"}\n{"ts": "2", "wh')
    bots._append(bots.p("chats", f"{n}.jsonl"), {"ts": "3", "who": "bot", "text": "three"})
    assert [m["text"] for m in bots.chat_log(n)] == ["one", "three"], bots.chat_log(n)


@check
def bus_from_four_programs():
    fresh()
    workers("post", ["a", "b", "c", "d"], 300)
    rows = bots.read_bus()
    assert len({r["text"] for r in rows}) == 1200 and len(rows) == 1200, f"{len(rows)} of 1200 messages"


@check
def state_from_two_programs():
    fresh()
    lost = workers("state", ["a", "b"], 200)
    assert lost == [0, 0], f"lost updates {lost} of 200 each"


@check
def two_bots_added_at_once():
    fresh(); real, gate = bots.save_registry, threading.Barrier(2)
    def slow(reg):
        try:
            gate.wait(0.5)
        except threading.BrokenBarrierError:
            pass
        real(reg)
    bots.save_registry = slow
    try:
        ts = [threading.Thread(target=make, args=(t,)) for t in ("one", "two")]
        [t.start() for t in ts]; [t.join() for t in ts]
    finally:
        bots.save_registry = real
    assert sorted(b["name"] for b in bots.load_registry()["bots"]) == ["one_bot1", "two_bot1"], bots.load_registry()


@check
def start_clicked_twice():
    fresh(); n = make(); real, started = subprocess.Popen, []
    def popen(cmd, *a, **k):
        if "_exec" in cmd:
            time.sleep(0.3)
            q = sleeper_real()
            started.append(q)
            return q
        return real(cmd, *a, **k)
    sleeper_real = lambda: real([sys.executable, "-c", "import time; time.sleep(60)"], creationflags=NOWIN)
    bots.subprocess.Popen = popen
    try:
        ts = [threading.Thread(target=bots.launch, args=(n,)) for _ in range(2)]
        [t.start() for t in ts]; [t.join() for t in ts]
    finally:
        bots.subprocess.Popen = real
        [q.kill() for q in started]
    assert len(started) == 1, f"{len(started)} programs started for one bot"


@check
def reused_number_is_not_the_bot():
    fresh(); n = make(); q = sleeper()
    try:
        bots.write_state(n, pid=q.pid, mode="schedule", started="2026-01-02 03:04:05")
        assert not bots.running(n), "a stranger's program counts as the bot"
        bots.halt(n)
        time.sleep(0.3)
        assert q.poll() is None, "halt ended a stranger's program"
    finally:
        q.kill()


@check
def answer_done_spares_a_reused_number():
    fresh(); n = make(); q = sleeper()
    try:
        bots._write_json(bots.p("procs.json"), {str(q.pid): {"pid": q.pid, "bot": n, "id": "B001", "label": f"B001 {n}: run", "kind": "claude",
                                                "started": "2026-01-02 03:04:05", "started_t": time.time() - 86400}})
        assert not [x for x in bots.scan_procs() if x["pid"] == q.pid], "a stranger's program is listed as the bot's"
        try:
            bots.proc_answer(q.pid, False)
        except KeyError:
            pass
        time.sleep(0.3)
        assert q.poll() is None, "DONE ended a stranger's program"
    finally:
        q.kill()


@check
def answer_done_works_when_the_program_list_fails():
    fresh(); n = make(); q = sleeper(); real = bots.system_procs
    bots.proc_add(q.pid, n, f"B001 {n}: run", "claude")
    bots.system_procs = lambda: []
    try:
        row = bots.proc_answer(q.pid, False)
        q.wait(timeout=30)
        assert "already ended" not in row["text"], row
    finally:
        bots.system_procs = real
        q.kill()


@check
def program_list_with_odd_command_lines():
    odd = "import time; time.sleep(60)  # Times-Italic " + ("'" + '"' + chr(92) + '"' + "' \u00e9 ") * 1500
    q = subprocess.Popen([sys.executable, "-c", odd], creationflags=NOWIN)
    try:
        rows = {r["pid"]: r for r in bots.system_procs()}
        assert os.getpid() in rows and q.pid in rows, f"{len(rows)} programs listed"
        assert "Times-Italic" in rows[q.pid]["cmd"] and rows[q.pid]["ppid"] == os.getpid(), rows[q.pid]["cmd"][:200]
    finally:
        q.kill()


@check
def child_left_behind_does_not_hold_the_run():
    fresh(); n = make(); os.environ["FAULT_MODE"] = "orphan"
    t = time.time(); r = bots.run_once(n); s = time.time() - t
    assert r["exit"] == 0 and r["summary"] == "all fine", r
    assert s < 45, f"the run waited {s:.1f} s for a program it had left behind"


@check
def wizard_does_not_wait_for_a_child_left_behind():
    fresh(); os.environ["FAULT_MODE"] = "orphan"
    t = time.time(); r = bots.wizard_ask([{"who": "you", "msg": "hello"}])
    assert "all fine" in r["say"] and time.time() - t < 45, f"{time.time() - t:.1f} s"


@check
def wizard_reply_with_odd_types():
    fresh(); os.environ["FAULT_MODE"] = "wizard"
    assert bots.wizard_ask([{"who": "you", "msg": "hello"}])["types"] == ["scout"]


@check
def three_schedules_resumed_keep_the_limit():
    fresh(); names = [make(t) for t in ("one", "two", "three")]; os.environ["FAULT_MODE"] = "slow"
    for n in names:
        bots._edit_bot(n, lambda b: b.__setitem__("trigger", {"every_min": 15}))
        bots.write_state(n, wanted=True, last_start="2026-01-02 03:04:05", last_end="2026-01-02 03:04:06")
    most, end = 0, time.time() + 50
    try:
        bots.resume_wanted()
        while time.time() < end and not all(bots.read_state(n).get("runs") for n in names):
            most = max(most, sum(bots.in_run(n) for n in names))
            time.sleep(0.05)
        done = [bots.read_state(n).get("runs", 0) for n in names]
    finally:
        [bots.halt(n) for n in names]
    assert most <= bots.MAX_PARALLEL and done == [1, 1, 1], f"{most} at once, runs {done}"


@check
def schedule_survives_a_run_that_breaks():
    fresh(); n = make(); bots._edit_bot(n, lambda b: b.__setitem__("trigger", {"every_min": 0.0001})); real, calls = bots.run_once, []
    def broken(name):
        calls.append(name)
        if len(calls) == 1:
            raise OSError(28, "disk full")
        put(bots.p("state", f"{n}.stop"), "")
        return {}
    bots.run_once = broken
    try:
        bots._loop(n, False)
    except OSError:
        pass
    finally:
        bots.run_once = real
    assert len(calls) == 2, f"{len(calls)} run, then the schedule ended"


@check
def card_tabs_and_duties_from_two_places():
    fresh(); n = make(); bad = []
    def duty():
        for i in range(60):
            bots.set_duties(n, "general", str(i))
    def tabs():
        for i in range(60):
            bots.card_tab_add(n, f"tab {i}")
    ts = [threading.Thread(target=f) for f in (duty, tabs)]
    [t.start() for t in ts]; [t.join() for t in ts]
    t = bots.card_tabs(n)
    assert len(t) == 60 and len({x["id"] for x in t}) == 60 and bots.duties(n)["general"] == "59", (len(t), len({x["id"] for x in t}), bots.duties(n))


@check
def time_limit_ends_the_run():
    fresh(); n = make(); bots._edit_bot(n, lambda b: b.__setitem__("timeout_s", 1)); os.environ["FAULT_MODE"] = "hang"
    t = time.time(); r = bots.run_once(n)
    assert r["exit"] == -1 and "timed out" in bots.run_report(n)["text"], r
    assert time.time() - t < 60, time.time() - t


@check
def half_an_emoji_in_an_answer():
    fresh(); n = make(); os.environ["FAULT_MODE"] = "surrogate"
    r = bots.run_once(n)
    assert r["exit"] == 0 and bots.read_state(n).get("last_end") and bots.read_bus()[-1]["kind"] == "result"


@check
def service_stage_changing_a_locked_file_is_reported():
    d = fresh(); lock = os.path.join(d, "locked.txt"); put(lock, "mine")
    names = [bots.add_bot("Read the folder and report.", READS, "x", {"level": "app"}, name_=t, types=[t])["name"] for t in ("librarian", "scout")]
    bots.set_locked(lock); bots.set_perms(names[0], "full")
    t = bots.open_service("resource_finder", "yes open it")["name"]
    os.environ.update(FAULT_MODE="touch", FAKE_TOUCH=lock)
    bots.run_once(t)
    assert [m for m in bots.read_bus() if m["kind"] == "lock"], "no report"


@check
def group_chat_changing_a_locked_file_is_reported():
    d = fresh(); lock = os.path.join(d, "locked.txt"); put(lock, "mine")
    n = make(); bots.set_locked(lock); bots.set_perms(n, "full")
    os.environ.update(FAULT_MODE="touch", FAKE_TOUCH=lock)
    bots.group_chat("hello")
    assert [m for m in bots.read_bus() if m["kind"] == "lock"], "no report"


@check
def schedule_set_while_paused_starts_on_resume():
    fresh(); n = make(); bots.pause_all(); bots.set_frequency(n, 15)
    r = bots.resume_all()
    try:
        assert r["started"] == [n], r
    finally:
        bots.halt(n)


@check
def schedule_set_during_a_single_run_keeps_going():
    fresh(); n = make(); os.environ["FAULT_MODE"] = "slow"
    bots.launch(n)
    end = time.time() + 30
    while time.time() < end and not bots.read_state(n).get("last_start"):
        time.sleep(0.05)
    bots.set_frequency(n, 15)
    end = time.time() + 40
    while time.time() < end and not bots.read_state(n).get("next_due"):
        time.sleep(0.1)
    try:
        assert bots.running(n) and bots.read_state(n).get("next_due"), bots.read_state(n)
    finally:
        bots.halt(n)


@check
def inbox_watch_sees_a_message_answered_between_looks():
    fresh(); n = make(); bots._edit_bot(n, lambda b: b.__setitem__("kind", "session"))
    said, step = [], {"n": 0}
    class Stop(Exception):
        pass
    def nap(_):
        step["n"] += 1
        if step["n"] == 1:
            bots.chat(n, "are you there"); bots.reply(n, "yes")
        else:
            raise Stop
    real = bots.time.sleep
    bots.print = lambda *a, **k: said.append(a[0])
    bots.time.sleep = nap
    try:
        bots.inbox_watch(n)
    except Stop:
        pass
    finally:
        bots.time.sleep = real
        del bots.print
    assert len(said) == 1 and "are you there" in said[0], said


class Tabs:
    def __init__(self, *_):
        pass
    def list(self):
        return []
    def _meta(self, _):
        raise OSError


@check
def farm_with_bad_bytes_in_history():
    d = fresh(); make(); put(os.path.join(d, "history.md"), b"one\n\xff\xfe\ntwo\n")
    s = botfarm.snapshot(d, Tabs())
    assert s["app"]["history_lines"] == 3 and len(s["bots"]) == 1, s["app"]


def logged(d, kind="duck"):
    out = []
    for top, _, files in os.walk(os.path.join(d, "logs", kind)):
        for f in sorted(files):
            if f.endswith(".jsonl"):
                for line in open(os.path.join(top, f), encoding="utf-8", errors="replace"):
                    try:
                        out.append(json.loads(line)["content"])
                    except ValueError:
                        out.append("TORN")
    return out


def said(*texts):
    return [{"role": "user", "content": t} for t in texts]


def forget():
    chatlog._seen.clear()


@check
def chat_logged_once_and_repeats_counted():
    d = fresh(); forget()
    chatlog.record(d, "chats", "c1", "T", said("a")); chatlog.record(d, "chats", "c1", "Renamed", said("a", "a", "b")); forget()
    chatlog.record(d, "chats", "c1", "Renamed", said("a", "a", "b"))
    assert logged(d, "chats") == ["a", "a", "b"], logged(d, "chats")


@check
def message_is_logged_after_a_failed_write():
    d = fresh(); forget(); real = chatlog._append
    def full(*a):
        raise OSError(28, "disk full")
    chatlog._append = full
    try:
        chatlog.record(d, "duck", "duck", "Q", said("keep me"))
    finally:
        chatlog._append = real
    chatlog.record(d, "duck", "duck", "Q", said("keep me"))
    assert logged(d) == ["keep me"], logged(d)


@check
def half_an_emoji_does_not_lose_the_chat():
    d = fresh(); forget()
    chatlog.record(d, "duck", "duck", "Q", said("good one", "bad \ud83d one", "last one"))
    got = logged(d)
    assert len(got) == 3 and got[0] == "good one" and got[2] == "last one", got


@check
def chat_index_of_the_wrong_shape():
    for bad in ("[]", '{"chats/c1": 5}'):
        d = fresh(); forget(); put(os.path.join(d, "logs", "index.json"), bad)
        assert chatlog.record(d, "chats", "c1", "T", said("a")) == 1


@check
def seen_list_of_the_wrong_shape():
    d = fresh(); forget(); put(os.path.join(d, "logs", "duck", "seen.json"), "[]")
    assert chatlog.record(d, "duck", "duck", "Q", said("a")) == 1


@check
def lost_seen_list_does_not_double_the_chat():
    d = fresh(); forget(); chatlog.record(d, "duck", "duck", "Q", said("a", "b", "b"))
    put(os.path.join(d, "logs", "duck", "seen.json"), '{"half": '); forget()
    chatlog.record(d, "duck", "duck", "Q", said("a", "b", "b", "c"))
    assert logged(d) == ["a", "b", "b", "c"], logged(d)


@check
def lost_index_does_not_double_a_renamed_chat():
    d = fresh(); forget(); chatlog.record(d, "chats", "c1", "Old name", said("a"))
    put(os.path.join(d, "logs", "index.json"), '{"cha'); forget()
    chatlog.record(d, "chats", "c1", "New name", said("a", "b"))
    assert logged(d, "chats") == ["a", "b"], logged(d, "chats")


@check
def chat_line_after_a_torn_one():
    d = fresh(); forget()
    put(os.path.join(d, "logs", "duck", time.strftime("%Y-%m-%d") + ".jsonl"), '{"content": "ha')
    chatlog.record(d, "duck", "duck", "Q", said("whole"))
    assert logged(d) == ["TORN", "whole"], logged(d)


@check
def window_pictures_free_their_memory():
    if os.name != "nt":
        return
    import ctypes
    u, k = ctypes.windll.user32, ctypes.windll.kernel32
    k.GetCurrentProcess.restype = ctypes.c_void_p
    count = lambda: u.GetGuiResources(ctypes.c_void_p(k.GetCurrentProcess()), 0)
    u.GetDesktopWindow.restype = ctypes.c_void_p
    h = u.GetDesktopWindow()
    if not chatlog.capture_window(h):
        return
    a = count()
    for _ in range(5):
        chatlog.capture_window(h)
    assert count() - a < 3, f"{count() - a} pictures left in memory after 5"


def copy_of(d, home=None):
    rounds.SKIP_PARTS, rounds.HOME = (), home or os.path.join(d, "home")
    rounds._cache.clear()
    dd = os.path.join(d, "data")
    put(os.path.join(dd, "tabs", "good1", "meta.json"), json.dumps({"name": "Good", "current": 1, "versions": [{"n": 1, "file": "v001.html"}]}))
    put(os.path.join(dd, "tabs", "good1", "v001.html"), "<title>Good</title><h1>Hi there</h1>")
    return dd


@check
def rounds_main_path():
    dd = copy_of(fresh()); r = rounds.make_rounds(dd)
    assert [t["name"] for t in r["catalog"]] == ["Good"] and r["new"][0]["kind"] == "first"
    assert rounds.make_rounds(dd)["new"] == [] and len(rounds.events(dd)) == 1


@check
def rounds_with_one_bad_tab():
    for bad in ("[]", '{"versions": [{"n": "x"}], "current": "x"}', '{"versions": 5}', '{"name": 7, "versions": [{"n": 1, "file": 3}]}'):
        dd = copy_of(fresh()); put(os.path.join(dd, "tabs", "bad1", "meta.json"), bad)
        assert "Good" in [t["name"] for t in rounds.make_rounds(dd)["catalog"]], bad


@check
def rounds_with_a_bad_bot_list():
    for bad in ("[]", '{"bots": null}'):
        dd = copy_of(fresh()); put(os.path.join(dd, "bots", "registry.json"), bad)
        assert rounds.make_rounds(dd)["bots"] == []


@check
def rounds_with_a_bad_last_round():
    for bad in ("[1]", '{"catalog": [{}], "bots": [5], "copies": [{}]}'):
        dd = copy_of(fresh()); put(os.path.join(dd, "rounds", "latest.json"), bad)
        assert len(rounds.make_rounds(dd)["catalog"]) == 1
        assert rounds.make_rounds(dd)["new"] == []


@check
def rounds_with_a_bad_projects_file():
    for bad in ("null", '[{"path": 5}]'):
        dd = copy_of(fresh()); put(os.path.join(dd, "projects_elsewhere.json"), bad)
        assert len(rounds.make_rounds(dd)["catalog"]) == 1


@check
def rounds_with_a_bad_version_file():
    d = fresh(); home = os.path.join(d, "home"); os.makedirs(os.path.join(home, "other", "data", "tabs"))
    put(os.path.join(home, "other", "VERSION"), "1.2".encode("utf-16"))
    assert len(rounds.make_rounds(copy_of(d, home))["catalog"]) == 1


@check
def rounds_with_bad_bytes_in_events():
    dd = copy_of(fresh()); put(os.path.join(dd, "rounds", "events.jsonl"), b'{"t": 1}\n\xff\xfe\n5\n')
    assert rounds.state(dd)["events"] == [{"t": 1}]


@check
def watch_settings_of_the_wrong_shape():
    for bad in ("[]", '{"on": true, "minutes": "soon"}', '{"on": true, "last": "x"}', '{"minutes": Infinity}'):
        dd = copy_of(fresh()); put(os.path.join(dd, "rounds", "watch.json"), bad)
        assert rounds.watch_settings(dd)["minutes"] == 30, bad
        rounds.state(dd)


@check
def watch_settings_from_two_places():
    dd = copy_of(fresh()); rounds.set_watch(dd, on=False, minutes=30); bad = []
    def go(key, vals):
        for i in range(120):
            try:
                rounds.set_watch(dd, **{key: vals[i % 2]})
                if rounds.watch_settings(dd)[key] != vals[i % 2]:
                    bad.append(key)
            except Exception as e:
                bad.append(repr(e))
    ts = [threading.Thread(target=go, args=x) for x in (("on", (True, False)), ("minutes", (10, 20)))]
    [t.start() for t in ts]; [t.join() for t in ts]
    assert not bad, f"{len(bad)} of 240 changes lost, e.g. {bad[0]}"


if __name__ == "__main__":
    want, bad = [w for w in sys.argv[1:] if not w.startswith("part=")], 0
    todo = [f for f in CHECKS if not want or any(w in f.__name__ for w in want)]
    for w in sys.argv[1:]:
        if w.startswith("part="):
            k, n = map(int, w[5:].split("/"))
            todo = todo[k - 1::n]
    for fn in todo:
        try:
            fn()
            print("PASS", fn.__name__, flush=True)
        except Exception as e:
            bad += 1
            print("FAIL", fn.__name__, f"[{type(e).__name__}: {str(e)[:220]}]", flush=True)
    print(f"{len(todo) - bad} of {len(todo)} passed")
    sys.exit(1 if bad else 0)
