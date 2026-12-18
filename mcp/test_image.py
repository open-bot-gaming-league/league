"""The image (deploy/cloudrun/Dockerfile) copies mcp/'s modules by name:
every module the server and the jobs import must be one of
them, or the image starts and fails on its first import. And the local
stack (deploy/local/run.sh) builds the image by replaying the Dockerfile
with deploy/local/image.py: every instruction must be one it replays."""

import ast
import glob
import importlib.util
import json
import os
import re
import shlex

MCP = os.path.dirname(os.path.abspath(__file__))
DOCKERFILE = os.path.join(MCP, "..", "deploy", "cloudrun", "Dockerfile")
ENTRY = ("server", "finalize", "check_job", "session_worker")  # the services' commands, and the jobs' (*-job.yaml)


def _local_imports(name):
    with open(os.path.join(MCP, name + ".py"), encoding="utf-8") as f:
        tree = ast.parse(f.read())
    for node in ast.walk(tree):
        names = [a.name for a in node.names] if isinstance(node, ast.Import) else \
            [node.module] if isinstance(node, ast.ImportFrom) and node.module and node.level == 0 else []
        for n in names:
            top = n.split(".")[0]
            if os.path.isfile(os.path.join(MCP, top + ".py")):
                yield top


def test_the_image_copies_every_module_the_server_and_the_job_import():
    with open(DOCKERFILE, encoding="utf-8") as f:
        copied = set(re.findall(r"\bmcp/(\w+)\.py\b", "\n".join(l for l in f if l.startswith("COPY "))))
    needed, todo = set(), list(ENTRY)
    while todo:
        name = todo.pop()
        if name not in needed:
            needed.add(name)
            todo.extend(_local_imports(name))
    assert "division_pool" in needed and needed <= copied, sorted(needed - copied)


def test_the_image_has_what_every_job_runs():
    """Each job (deploy/cloudrun/*-job.yaml, and the wave jobs
    session_jobs.py writes) runs a command from the service's image: a
    script of mcp/'s that the image copies and the module test above
    follows, or a Go binary that a builder stage builds and the runtime
    stage copies to that path."""
    import session_jobs

    with open(DOCKERFILE, encoding="utf-8") as f:
        text = f.read()
    built = set(re.findall(r"^RUN go build (?:.* )?-o /out/(\w+) ", text, re.M))
    copied = {"/app/" + dest.removeprefix("./"): out
              for out, dest in re.findall(r"^COPY --from=\w+ /out/(\w+) (\S+)$", text, re.M)}
    jobs = sorted(glob.glob(os.path.join(MCP, "..", "deploy", "cloudrun", "*-job.yaml")))
    assert jobs, jobs  # the finalize job
    commands = []
    for path in jobs:
        with open(path, encoding="utf-8") as f:
            commands.append((path, json.loads(re.search(r"^\s*command: (\[.*\])$", f.read(), re.M).group(1))))
    commands.append(("session_jobs.py", [session_jobs.COMMAND]))
    for path, command in commands:
        if command[0] == "python":
            script = re.fullmatch(r"\./mcp/(\w+)\.py", command[1])
            assert script and script.group(1) in ENTRY and f"mcp/{script.group(1)}.py" in text, (path, command)
        else:
            assert copied.get(command[0]) in built, (path, command[0])


STAMP = '-ldflags "-X github.com/open-bot-gaming-league/league/poker/arena/session.stampedRevision=${OBGL_GIT_SHA}"'


def test_every_session_program_in_the_image_names_its_source_revision():
    """The builder stages copy the tree without .git, so a session
    program's source revision (session.RunnerVersion, which plans and
    records carry) is stamped in from the build arg: the arena stage
    declares the ARG and each of its builds stamps it. The table server
    links no session code, so a stamp there would set nothing; it has
    none. The wasm guests are bots, not programs, and carry none."""
    image = _image_py()
    with open(DOCKERFILE, encoding="utf-8") as f:
        lines = image.logical_lines(f.read())
    stage, declared, stamped = None, set(), []
    for line in lines:
        op, _, rest = line.partition(" ")
        if op == "FROM":
            stage, declared = rest, set()
        elif op == "ARG":
            declared.add(rest.partition("=")[0])
        elif op == "RUN" and rest.startswith("go build ") and "-buildmode=c-shared" not in rest:
            if stage.endswith(" AS arenabuilder"):
                assert STAMP in rest and "OBGL_GIT_SHA" in declared, (stage, rest)
                stamped.append(rest.rsplit(" ", 1)[1])
            else:
                assert "stampedRevision" not in rest, (stage, rest)
    assert stamped == ["./cmd/botcheck", "./cmd/ringtable", "./session/cmd/sessionplan", "./session/cmd/sessionjob"], stamped


def test_the_image_copies_the_files_the_pages_are_served_from():
    """The session pages (session_web.STATIC), Your bots
    (account_web.BOTS_STATIC) and the league's header on every page
    (league_header.SITE_FILES, its mark from oauth/marks/) serve files
    from these folders:
    one not copied is a page with no script."""
    with open(DOCKERFILE, encoding="utf-8") as f:
        copies = [l.split() for l in f if l.startswith("COPY ")]
    for folder in ("sessions", "bots", "site", "oauth"):
        assert ["COPY", f"mcp/{folder}/", f"./mcp/{folder}/"] in copies, folder


def test_the_checks_house_bots_are_files_the_image_makes():
    """OBGL_BOTCHECK_HOUSE (bots.GoBotCheck.measure's house bots) names
    modules the image builds into ./arena/ring/ and precompiles into
    OBGL_BOTCHECK_NATIVE, and animals' data it copies there."""
    with open(DOCKERFILE, encoding="utf-8") as f:
        text = f.read()
    env = dict(tok.partition("=")[::2] for line in re.findall(r"^ENV (.+)$", text, re.M) for tok in shlex.split(line))
    specs = env["OBGL_BOTCHECK_HOUSE"].split()
    assert len(specs) == 4 and env["OBGL_BOTCHECK_NATIVE"] == "./arena/ring/native", env
    assert "COPY --from=guestbuilder /out/ring/ ./arena/ring/" in text
    assert "COPY poker/arena/guests/tgen/animals/ ./arena/ring/animals/" in text
    for spec in specs:
        _, _, place = spec.partition("=")
        module, _, data = place.partition("@")
        name = module.removeprefix("./arena/ring/")
        assert f"-o /out/ring/{name} " in text and "precompile ./arena/ring/native" in text and f"./arena/ring/{name}" in text, spec
        animal = data.removeprefix("./arena/ring/animals/")
        assert os.path.isdir(os.path.join(MCP, "..", "poker", "arena", "guests", "tgen", "animals", animal)), spec


def test_the_ring_tables_default_pool_holds_the_session_pool_precompiled():
    """entrypoint.sh's default OBGL_RING_BOTS seats every bot of the session
    pool (deploy/cloudrun/session-pool.json), from the module and data the
    pool names, and may seat more; every module is one the image
    precompiles."""
    with open(DOCKERFILE, encoding="utf-8") as f:
        text = f.read()
    with open(os.path.join(MCP, "..", "deploy", "cloudrun", "entrypoint.sh"), encoding="utf-8") as f:
        default = re.search(r'RING_BOTS="\$\{OBGL_RING_BOTS:-([^}]*)\}"', f.read()).group(1)
    with open(os.path.join(MCP, "..", "deploy", "cloudrun", "session-pool.json"), encoding="utf-8") as f:
        pool = {b["name"]: ("./" + b["module"], "./" + b["data"] if "data" in b else "") for b in json.load(f)["bots"]}
    precompiled = re.search(r"^RUN ./arena/bin/ringtable precompile ./arena/ring/native (.+)$", text, re.M).group(1).split()
    ring = {}
    for spec in default.split():
        name, _, place = spec.partition("=")
        module, _, data = place.partition("@")
        ring[name] = (module, data)
        assert module in precompiled, spec
    assert {name: ring.get(name) for name in pool} == pool and len(ring) > len(pool)


def test_every_ring_module_built_is_precompiled_and_every_ring_data_dir_is_seated():
    """Nothing built or staged for the ring goes unused: each module the
    guest builder writes to /out/ring/ is one the image precompiles, and
    each directory ring-data.sha256 pins is the data of a bot the ring
    table's default pool or the session pool seats."""
    with open(DOCKERFILE, encoding="utf-8") as f:
        text = f.read()
    built = {"./arena/ring/" + m for m in re.findall(r"-o /out/ring/(\S+\.wasm) ", text)}
    precompiled = set(re.search(r"^RUN ./arena/bin/ringtable precompile ./arena/ring/native (.+)$", text, re.M).group(1).split())
    assert built and built <= precompiled, built - precompiled
    with open(os.path.join(MCP, "..", "deploy", "cloudrun", "entrypoint.sh"), encoding="utf-8") as f:
        default = re.search(r'RING_BOTS="\$\{OBGL_RING_BOTS:-([^}]*)\}"', f.read()).group(1)
    seated = {spec.partition("@")[2].removeprefix("./table/data/") for spec in default.split() if "@" in spec}
    with open(os.path.join(MCP, "..", "deploy", "cloudrun", "session-pool.json"), encoding="utf-8") as f:
        seated |= {b["data"].removeprefix("table/data/") for b in json.load(f)["bots"] if "data" in b}
    with open(os.path.join(MCP, "..", "deploy", "local", "ring-data.sha256"), encoding="utf-8") as f:
        pinned = {line.split()[1].split("/")[0] for line in f if line.strip() and not line.startswith("#")}
    assert pinned and pinned == seated, (pinned, seated)


def _image_py():
    spec = importlib.util.spec_from_file_location(
        "image_py", os.path.join(MCP, "..", "deploy", "local", "image.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_the_local_stack_replays_every_dockerfile_instruction():
    image = _image_py()
    with open(DOCKERFILE, encoding="utf-8") as f:
        lines = image.logical_lines(f.read())
    runs = 0
    for line in lines:
        op, _, rest = line.partition(" ")
        assert op.isupper() and hasattr(image.Image, op), line
        if op == "RUN":
            image.run_form(rest.strip())  # exits (SystemExit) on a form image.py does not replay
            runs += 1
    assert runs > 0


def test_image_py_gives_a_build_arg_to_every_stage_that_declares_it(tmp_path):
    """As docker: a --build-arg is the value of each stage's ARG of that
    name (not the first stage's only), a stage that does not declare it
    does not see it, and a go build's flags are expanded with it."""
    image = _image_py()
    img = image.Image(str(tmp_path), str(tmp_path / "out"), str(tmp_path / "venvs"), {"OBGL_GIT_SHA": "abc123"})
    seen = []
    for stage in ("one", "two", "three"):
        img.FROM(f"golang AS {stage}")
        if stage != "two":
            img.ARG("OBGL_GIT_SHA")
        seen.append(img.expand("-X pkg.v=${OBGL_GIT_SHA}"))
    assert seen == ["-X pkg.v=abc123", "-X pkg.v=", "-X pkg.v=abc123"]
    kind, (flags, out, pkg) = image.run_form('go build -ldflags "-X pkg.v=${OBGL_GIT_SHA}" -o /out/x ./cmd/x')
    assert (kind, flags, out, pkg) == ("go build", ["-ldflags", "-X pkg.v=${OBGL_GIT_SHA}"], "/out/x", "./cmd/x")


def test_image_py_refuses_a_run_form_it_does_not_know():
    image = _image_py()
    for rest in ("cp -r a b", "go build -race -o out ./pkg", "cd x && sha256sum -c m", "sha256sum -c /abs/m"):
        try:
            image.run_form(rest)
        except SystemExit:
            continue
        raise AssertionError(f"accepted {rest!r}")


def test_the_session_job_loads_the_session_pool_from_the_images_artifacts():
    """OBGL_SESSION_NATIVE (sessionjob: session.LoadTrusted) is the
    directory the image precompiles into, given whole (the job runs from
    anywhere), and every module of the session pool is precompiled there."""
    with open(DOCKERFILE, encoding="utf-8") as f:
        text = f.read()
    env = dict(tok.partition("=")[::2] for line in re.findall(r"^ENV (.+)$", text, re.M) for tok in shlex.split(line))
    assert env["OBGL_SESSION_NATIVE"] == "/app/arena/ring/native"
    assert re.search(r"^WORKDIR /app$", text, re.M)
    precompiled = re.search(r"^RUN ./arena/bin/ringtable precompile ./arena/ring/native (.+)$", text, re.M).group(1).split()
    with open(os.path.join(MCP, "..", "deploy", "cloudrun", "session-pool.json"), encoding="utf-8") as f:
        for b in json.load(f)["bots"]:
            assert "./" + b["module"] in precompiled, b["name"]


def _ring_service(tmp_path, env):
    """Runs entrypoint.sh as the ring service, in a copy of the image's
    layout whose ringtable says the arguments it was given: they answer, a
    line each."""
    import shutil
    import subprocess
    shutil.copy(os.path.join(MCP, "..", "deploy", "cloudrun", "entrypoint.sh"), tmp_path / "entrypoint.sh")
    (tmp_path / "arena" / "bin").mkdir(parents=True)
    ring = tmp_path / "arena" / "bin" / "ringtable"
    ring.write_text('#!/bin/sh\nfor a in "$@"; do echo "$a"; done\n')
    ring.chmod(0o755)
    run = subprocess.run(["sh", "./entrypoint.sh"], cwd=tmp_path, capture_output=True, text=True, timeout=30,
                         env={"PATH": os.environ["PATH"], "OBGL_SERVICE": "ring", **env})
    assert run.returncode == 0, run.stderr
    return run.stdout.split("\n")[:-1]


def test_the_ring_service_runs_the_ring_table_alone_on_its_port(tmp_path):
    """OBGL_SERVICE=ring execs the ring table, and nothing else, on $PORT,
    keeping snapshots, with the default pool precompiled; OBGL_RING_MEMORY
    and OBGL_RING_PEAKS give its memory cap and the pool's peaks, and
    OBGL_RING_READY the compiled versions it keeps ready."""
    args = _ring_service(tmp_path, {"PORT": "9123"})
    assert args[:8] == ["-addr", ":9123", "-snapshots", "-tables", "2", "-native", "./arena/ring/native", "-bot"]
    assert "-memory" not in args and "-peak" not in args and "-local-files" not in args and "-ready" not in args
    bots = [args[i + 1] for i, a in enumerate(args) if a == "-bot"]
    assert len(bots) == 6 and bots[0].startswith("Bass=")
    (tmp_path / "b").mkdir()
    args = _ring_service(tmp_path / "b", {"OBGL_RING_TABLES": "5", "OBGL_RING_MEMORY": "3221225472",
                                          "OBGL_RING_PEAKS": "Bass=1000 Perch=2000", "OBGL_RING_BOTS": "Bass=./b.wasm",
                                          "OBGL_RING_READY": "8"})
    assert args == ["-addr", ":8080", "-snapshots", "-tables", "5", "-native", "./arena/ring/native", "-bot", "Bass=./b.wasm",
                    "-ready", "8", "-memory", "3221225472", "-peak", "Bass=1000", "-peak", "Perch=2000"]


def test_the_site_starts_no_ring_table_of_its_own(tmp_path):
    """Without OBGL_SERVICE the entrypoint execs the MCP server alone: no
    ring table beside it, whatever OBGL_RING says (it once started one).
    The site reaches the ring table service at OBGL_RING_URL."""
    import shutil
    import subprocess
    shutil.copy(os.path.join(MCP, "..", "deploy", "cloudrun", "entrypoint.sh"), tmp_path / "entrypoint.sh")
    (tmp_path / "arena" / "bin").mkdir(parents=True)
    (tmp_path / "bin").mkdir()
    started = tmp_path / "ring-started"
    for path, text in ((tmp_path / "arena" / "bin" / "ringtable", f'#!/bin/sh\ntouch {started}\nsleep 5\n'),
                       (tmp_path / "bin" / "python", '#!/bin/sh\necho "$@ $OBGL_TRANSPORT"\n')):
        path.write_text(text)
        path.chmod(0o755)
    run = subprocess.run(["sh", "./entrypoint.sh"], cwd=tmp_path, capture_output=True, text=True, timeout=30,
                         env={"PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}", "OBGL_RING": "1"})
    assert run.returncode == 0 and run.stdout == "./mcp/server.py http\n", (run.stdout, run.stderr)
    assert not started.exists()


def test_the_image_never_lets_a_ring_table_take_files_from_this_machine():
    """ringtable -local-files (a version's files over http on this
    machine) is the local stack's alone (run.sh adds it): no branch of the
    image's entrypoint passes it, the service's or the site's."""
    with open(os.path.join(MCP, "..", "deploy", "cloudrun", "entrypoint.sh"), encoding="utf-8") as f:
        assert "local-files" not in f.read()
