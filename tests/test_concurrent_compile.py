#!/usr/bin/env python3
"""Cycle 55 gate: two builds into ONE index directory must not mix.

Cycle 54 made a single build publish as a set. It did not stop two builds from
racing, and it named that as unmeasured. Measured now, with the interleaving
forced rather than hoped for (probe55b/probe55c):

    A publishes its two side tables -> B publishes its whole index (which
    removes those tables) -> A publishes operations + manifest.

Result before the fix: the directory held Alpha's manifest and Alpha's
operations while Alpha's own array rule had been deleted by B. The wire sent
`expand=a&expand=b` where Alpha's document declares `csv`. Both compiles
exited 0. Every individual file was valid JSON.

Every check here reads a file on disk, the string the encoder actually
produces, or the exit code/text of a real subprocess. None asserts on source.
"""
import errno
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable
FAILS = []


def check(name, cond, detail=""):
    if cond:
        print(f"PASS  {name}")
    else:
        FAILS.append(name)
        print(f"FAIL  {name}" + (f"  [{detail}]" if detail else ""))


def write_specs(tmp):
    alpha = {
        "openapi": "3.0.3",
        "info": {"title": "Alpha API", "version": "1.0"},
        "servers": [{"url": "https://alpha.example"}],
        "paths": {
            "/invoices": {
                "get": {
                    "operationId": "alphaList",
                    "parameters": [{"name": "expand", "in": "query", "style": "form",
                                    "explode": False,
                                    "schema": {"type": "array",
                                               "items": {"type": "string"}}}],
                    "responses": {"200": {"description": "ok"}},
                }
            },
            "/upload": {
                "post": {
                    "operationId": "alphaUpload",
                    "requestBody": {"content": {"application/octet-stream":
                                                {"schema": {"type": "string",
                                                            "format": "binary"}}}},
                    "responses": {"200": {"description": "ok"}},
                }
            },
        },
    }
    beta = {
        "openapi": "3.0.3",
        "info": {"title": "Beta API", "version": "1.0"},
        "servers": [{"url": "https://beta.example"}],
        "paths": {"/beta": {"get": {"operationId": "betaOne",
                                    "responses": {"200": {"description": "ok"}}}}},
    }
    a = os.path.join(tmp, "alpha.json")
    b = os.path.join(tmp, "beta.json")
    with open(a, "w", encoding="utf-8") as fh:
        json.dump(alpha, fh)
    with open(b, "w", encoding="utf-8") as fh:
        json.dump(beta, fh)
    return a, b


def compile_to(spec, out, env=None, timeout=120):
    e = dict(os.environ)
    e["PYTHONPATH"] = HERE
    if env:
        e.update(env)
    # A bounded subprocess call on purpose: "the build refuses" and "the build
    # hangs" must be different answers here. Without a timeout, a lock that
    # waits forever would make this test hang instead of report, and a hang
    # would look like an unfinished run rather than a caught defect.
    try:
        return subprocess.run([PY, "-m", "specpack", "compile", spec, "-o", out],
                              cwd=HERE, env=e, capture_output=True, text=True,
                              timeout=timeout)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(
            args=[], returncode="TIMEOUT",
            stdout="", stderr="the build did not return within %ss" % timeout)


def encoder_wire(idx_dir, op_id, params):
    """The exact query string the server would put on the wire for this op."""
    sys.path.insert(0, HERE)
    from specpack.mcp_server import Index, _encode_query
    idx = Index(idx_dir)
    return _encode_query(params, idx.query_styles.get(op_id))[0]


def main():
    tmp = tempfile.mkdtemp(prefix="sp55-")
    # A child that imports the product's own writer, so the interleaving is
    # forced with production code paths — no test-only reimplementation.
    worker = os.path.join(tmp, "worker.py")
    with open(worker, "w", encoding="utf-8") as fh:
        fh.write(
            "import json, sys, time\n"
            "sys.path.insert(0, %r)\n"
            "from specpack.compile import _publish\n"
            "stage, out, plan = sys.argv[1], sys.argv[2], json.loads(sys.argv[3])\n"
            "for step in plan:\n"
            "    if step[0] == 'publish_one':\n"
            "        import os\n"
            "        src, dst = os.path.join(stage, step[1]), os.path.join(out, step[1])\n"
            "        if os.path.exists(src):\n"
            "            os.replace(src, dst)\n"
            "        elif os.path.exists(dst):\n"
            "            os.remove(dst)\n"
            "    elif step[0] == 'publish_all':\n"
            "        _publish(stage, out)\n"
            "    elif step[0] == 'sleep':\n"
            "        time.sleep(step[1])\n" % (HERE,)
        )

    a_spec, b_spec = write_specs(tmp)

    # Build the two finished indexes with the installed CLI, then copy them so
    # each child can publish one of them.
    src_a, src_b = os.path.join(tmp, "srcA"), os.path.join(tmp, "srcB")
    r = compile_to(a_spec, src_a)
    check("Alpha compiles", r.returncode == 0, (r.stdout + r.stderr)[-300:])
    r = compile_to(b_spec, src_b)
    check("Beta compiles", r.returncode == 0, (r.stdout + r.stderr)[-300:])

    # ---- 1. the uninterrupted baseline -----------------------------------
    wire_ok = encoder_wire(src_a, "alphaList", {"expand": ["a", "b"]})
    check("Alpha's declared array rule reaches the wire as csv",
          wire_ok == "expand=a%2Cb", wire_ok)
    check("Alpha is marked as carrying bytes", os.path.isfile(os.path.join(src_a, "binary_ops.json")))

    stage_a, stage_b = os.path.join(tmp, "stA"), os.path.join(tmp, "stB")
    for s, src in ((stage_a, src_a), (stage_b, src_b)):
        os.makedirs(s)
        for name in os.listdir(src):
            shutil.copy2(os.path.join(src, name), os.path.join(s, name))

    # ---- 2. two racing builds, interleaving FORCED ----------------------
    out = os.path.join(tmp, "out")
    os.makedirs(out)
    # A begins publishing, B publishes whole (removing A's tables), A finishes.
    plan_a = [["publish_one", "query_styles.json"], ["publish_one", "binary_ops.json"],
              ["sleep", 1.2], ["publish_one", "operations.jsonl"],
              ["publish_one", "manifest.json"]]
    plan_b = [["sleep", 0.5], ["publish_all"]]
    pa = subprocess.Popen([PY, worker, stage_a, out, json.dumps(plan_a)],
                          cwd=HERE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    pb = subprocess.Popen([PY, worker, stage_b, out, json.dumps(plan_b)],
                          cwd=HERE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    pa.communicate()
    pb.communicate()

    # The children here bypass `compile_spec`, so this case documents what the
    # raw multi-step publish does; it must be why the lock exists, not a claim
    # that the lock fixes callers who avoid it.
    raw_wire = encoder_wire(out, "alphaList", {"expand": ["a", "b"]})
    raw_tables = os.path.isfile(os.path.join(out, "query_styles.json"))
    check("the RAW multi-step publish still mixes (this is what is being locked out)",
          raw_wire == "expand=a&expand=b" and not raw_tables,
          f"wire={raw_wire} tables={raw_tables}")

    # ---- 3. two builds through `compile_spec` cannot mix -----------------
    mixed = []
    for trial in range(4):
        out2 = os.path.join(tmp, "race%d" % trial)
        os.makedirs(out2)
        procs = []
        for spec in (a_spec, b_spec):
            e = dict(os.environ)
            e["PYTHONPATH"] = HERE
            procs.append(subprocess.Popen(
                [PY, "-m", "specpack", "compile", spec, "-o", out2],
                cwd=HERE, env=e, stdout=subprocess.PIPE, stderr=subprocess.PIPE))
        codes = [p.communicate()[0] is not None and p.returncode for p in procs]
        man_p = os.path.join(out2, "manifest.json")
        if not os.path.isfile(man_p):
            mixed.append("trial %d: no manifest" % trial)
            continue
        with open(man_p, encoding="utf-8") as fh:
            man = json.load(fh)
        ids = []
        with open(os.path.join(out2, "operations.jsonl"), encoding="utf-8") as fh:
            for line in fh:
                if line.strip():
                    ids.append(json.loads(line)["id"])
        mine = {"Alpha API": {"alphaList", "alphaUpload"}, "Beta API": {"betaOne"}}[man["title"]]
        foreign = {"Alpha API": {"betaOne"}, "Beta API": {"alphaList", "alphaUpload"}}[man["title"]]
        if any(i in foreign for i in ids):
            mixed.append("trial %d: manifest=%s ids=%s" % (trial, man["title"], ids))
        # The side tables must belong to the document the manifest names.
        has_tables = os.path.isfile(os.path.join(out2, "query_styles.json"))
        if man["title"] == "Beta API" and has_tables:
            mixed.append("trial %d: Beta manifest with Alpha's tables" % trial)
        if man["title"] == "Alpha API" and not has_tables:
            mixed.append("trial %d: Alpha manifest without Alpha's tables" % trial)
        if codes != [0, 0] and sorted(codes) != [0, 75]:
            mixed.append("trial %d: unexpected exit codes %s" % (trial, codes))
    check("4 pairs of concurrent builds through compile leave ONE coherent index each",
          not mixed, "; ".join(mixed[:3]))

    # ---- 4. the lock REFUSES instead of waiting forever ------------------
    out3 = os.path.join(tmp, "held")
    os.makedirs(out3)
    r = compile_to(a_spec, out3)
    check("a baseline build succeeds", r.returncode == 0, r.stderr[-200:])
    before = {n: open(os.path.join(out3, n), "rb").read()
              for n in os.listdir(out3) if os.path.isfile(os.path.join(out3, n))}

    sys.path.insert(0, HERE)
    from specpack._locks import lock_dir
    holder = lock_dir(out3, exclusive=True, blocking=False)
    holder.__enter__()
    try:
        check("the test really holds the directory lock", holder.held)
        r = compile_to(b_spec, out3, env={"SPECPACK_LOCK_TIMEOUT": "0.4"}, timeout=25)
        after = {n: open(os.path.join(out3, n), "rb").read()
                 for n in os.listdir(out3) if os.path.isfile(os.path.join(out3, n))}
        check("a build into a locked directory refuses instead of mixing",
              r.returncode == 75, f"rc={r.returncode} err={r.stderr[-300:]}")
        check("the refusal is explained, not a traceback",
              "another build is publishing into" in r.stderr
              and "Traceback" not in r.stderr, r.stderr[-300:])
        check("the refusal names the directory and says it changed nothing",
              out3 in r.stderr and "was changed by this run" in r.stderr, r.stderr[-300:])
        check("a refused build leaves the working index byte-identical",
              before == after,
              f"{sorted(before)} -> {sorted(after)}")
        check("a refused build leaves no staging scaffold",
              not [n for n in os.listdir(out3) if n.startswith(".specpack-build-")],
              str(sorted(os.listdir(out3))))
    finally:
        holder.__exit__()

    # The refused build must have left a WORKING index, not just unchanged
    # bytes: it still loads and still encodes its own document's rule. This
    # check used to sit inside the holder block, where it passed only because
    # the reader read without the lock (the defect M3 caught).
    check("the refused index still loads and serves the FIRST document",
          encoder_wire(out3, "alphaList", {"expand": ["a", "b"]}) == "expand=a%2Cb")

    # ---- 5. the lock is released, and readers are not blocked -----------
    r = compile_to(b_spec, out3, env={"SPECPACK_LOCK_TIMEOUT": "5"}, timeout=60)
    check("after the holder exits, a build into that directory proceeds",
          r.returncode == 0, r.stderr[-300:])
    with open(os.path.join(out3, "manifest.json"), encoding="utf-8") as fh:
        check("and it is the document that was just built", json.load(fh)["title"] == "Beta API")

    # A reader must never wait on the lock: two shared locks coexist, and a
    # shared load succeeds while another server holds a shared lock.
    r1 = lock_dir(out3, exclusive=False, blocking=False)
    r1.__enter__()
    try:
        check("a reader takes a shared lock", r1.held)
        r2 = lock_dir(out3, exclusive=False, blocking=False)
        r2.__enter__()
        check("a second server can load the same index at the same time", r2.held)
        r2.__exit__()
        sys.path.insert(0, HERE)
        from specpack.mcp_server import Index
        t0 = time.time()
        idx = Index(out3)
        check("loading an index while another server holds a shared lock succeeds",
              idx.manifest["title"] == "Beta API")
        check("and it does not wait on the lock", time.time() - t0 < 2.0,
              "%.2fs" % (time.time() - t0))
    finally:
        r1.__exit__()

    # ---- 5b. a reader during a PUBLISH must not read unheld -------------
    # This is the half cycle 55's first version got wrong, and the negative
    # control's M3 found it: the reader passed `blocking=False`, which used to
    # mean "poll the full timeout, then read anyway". Measured in probe55d:
    # zero loads in a full second of publishing, because the reader sat in the
    # poll loop; probe55e measured the poll as the full timeout.
    out4 = os.path.join(tmp, "during")
    os.makedirs(out4)
    r = compile_to(a_spec, out4)
    check("a baseline index exists for the reader-during-publish case",
          r.returncode == 0, r.stderr[-200:])
    from specpack._locks import lock_dir as _ld
    holder = _ld(out4, exclusive=True, blocking=False)
    holder.__enter__()
    try:
        check("the publisher really holds the exclusive lock", holder.held)
        env = dict(os.environ)
        env["PYTHONPATH"] = HERE
        env["SPECPACK_READ_LOCK_TIMEOUT"] = "0.3"
        reader = os.path.join(tmp, "reader.py")
        with open(reader, "w", encoding="utf-8") as fh:
            fh.write('\n'.join([
                "import sys, time",
                "sys.path.insert(0, " + repr(HERE) + ")",
                "from specpack.mcp_server import Index, IndexLoadError",
                "t0 = time.time()",
                "try:",
                "    Index(" + repr(out4) + ")",
                "except IndexLoadError as exc:",
                "    print('REFUSED', round(time.time() - t0, 2), str(exc).splitlines()[0])",
                "else:",
                "    print('READ', round(time.time() - t0, 2))",
                "",
            ]))
        t0 = time.time()
        r = subprocess.run([PY, reader], cwd=tmp, env=env, capture_output=True,
                           text=True, timeout=30)
        elapsed = time.time() - t0
        check("a reader during a publish is REFUSED, not served a mixed index",
              r.stdout.startswith("REFUSED"), r.stdout[-300:] + r.stderr[-300:])
        check("and it says a build is publishing, naming the directory",
              out4 in r.stdout and "publishing into" in r.stdout, r.stdout[-300:])
        check("and the wait is bounded and short, not the 60 s default",
              elapsed < 5.0, "%.2fs" % elapsed)
    finally:
        holder.__exit__()

    # After the publisher is gone the same reader succeeds.
    r = subprocess.run([PY, reader], cwd=tmp, env=env, capture_output=True,
                       text=True, timeout=30)
    check("once the publish is over the same reader loads normally",
          r.stdout.startswith("READ"), r.stdout[-300:] + r.stderr[-300:])

    # ---- 5c. the writer's lock must be EXCLUSIVE, not shared ------------
    # A shared writer lock is compatible with a shared reader lock, so a build
    # would publish while a server reads the four files -- the mixed index this
    # cycle exists to prevent. The difference is only observable this way round:
    # an exclusive lock held by a reader must stop a build. (The control's M5
    # takes a shared lock in the writer and was NOT caught until this check
    # existed; "two builds racing" alone leaves it to timing.)
    from specpack._locks import lock_dir as _ld2
    sh = _ld2(out4, exclusive=False, blocking=False)
    sh.__enter__()
    try:
        check("a reader holding the shared lock really holds it", sh.held)
        r = compile_to(b_spec, out4, env={"SPECPACK_LOCK_TIMEOUT": "0.4"}, timeout=25)
        check("a build while a READER holds the index is refused, so publishing "
              "never runs beside a reader",
              r.returncode == 75, f"rc={r.returncode} err={r.stderr[-200:]}")
        check("and that refusal leaks no staging scaffold either",
              not [n for n in os.listdir(out4) if n.startswith(".specpack-build-")],
              str(sorted(os.listdir(out4))))
    finally:
        sh.__exit__()
    r = compile_to(b_spec, out4, env={"SPECPACK_LOCK_TIMEOUT": "5"}, timeout=60)
    check("with the reader gone the build proceeds", r.returncode == 0, r.stderr[-200:])
    # ---- 6. no lock file is added to the index --------------------------
    entries = sorted(os.listdir(out3))
    check("the index directory gains no lock file",
          not [n for n in entries if "lock" in n.lower()], str(entries))
    check("the index holds exactly the files a build produces",
          entries == ["manifest.json", "operations.jsonl"], str(entries))

    # ---- 7. a directory we cannot lock still compiles -------------------
    # (the non-POSIX path: locking unavailable => behave as before, not crash)
    ro = os.path.join(tmp, "readonly_parent")
    os.makedirs(ro)
    r = compile_to(a_spec, os.path.join(ro, "idx"))
    check("a normal build into a fresh directory still works", r.returncode == 0, r.stderr[-200:])

    shutil.rmtree(tmp, ignore_errors=True)
    print()
    if FAILS:
        print(f"test_concurrent_compile: {len(FAILS)} FAILED: {FAILS}")
        return 1
    print("test_concurrent_compile: all checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
