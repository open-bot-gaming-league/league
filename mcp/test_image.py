"""The image (deploy/cloudrun/Dockerfile) copies mcp/'s modules by name:
every module the server and the ranked-table job import must be one of
them, or the image starts and fails on its first import. And the local
stack (deploy/local/run.sh) builds the image by replaying the Dockerfile
with deploy/local/image.py: every instruction must be one it replays."""

import ast
import glob
import importlib.util
import json
import os
import re

MCP = os.path.dirname(os.path.abspath(__file__))
DOCKERFILE = os.path.join(MCP, "..", "deploy", "cloudrun", "Dockerfile")
ENTRY = ("server", "ranked", "finalize", "session_worker")  # the services' commands, and the jobs' (ranked-job.yaml, finalize-job.yaml)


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
    assert "badges" in needed and needed <= copied, sorted(needed - copied)


def test_the_image_has_what_every_job_runs():
    """Each job (deploy/cloudrun/*-job.yaml) runs a command from the
    service's image: a script of mcp/'s that the image copies and the
    module test above follows, or a Go binary that a builder stage builds
    and the runtime stage copies to that path."""
    with open(DOCKERFILE, encoding="utf-8") as f:
        text = f.read()
    built = set(re.findall(r"^RUN go build -o /out/(\w+) ", text, re.M))
    copied = {"/app/" + dest.removeprefix("./"): out
              for out, dest in re.findall(r"^COPY --from=\w+ /out/(\w+) (\S+)$", text, re.M)}
    jobs = sorted(glob.glob(os.path.join(MCP, "..", "deploy", "cloudrun", "*-job.yaml")))
    assert len(jobs) >= 3, jobs  # the finalize, ranked and session jobs
    for path in jobs:
        with open(path, encoding="utf-8") as f:
            command = json.loads(re.search(r"^\s*command: (\[.*\])$", f.read(), re.M).group(1))
        if command[0] == "python":
            script = re.fullmatch(r"\./mcp/(\w+)\.py", command[1])
            assert script and script.group(1) in ENTRY and f"mcp/{script.group(1)}.py" in text, (path, command)
        else:
            assert copied.get(command[0]) in built, (path, command[0])


def test_the_image_copies_the_files_the_pages_are_served_from():
    """The session pages (session_web.STATIC) and the league's header on
    every page (league_header.SITE_FILES, its mark from oauth/marks/) serve
    files from these folders:
    one not copied is a page with no script."""
    with open(DOCKERFILE, encoding="utf-8") as f:
        copies = [l.split() for l in f if l.startswith("COPY ")]
    for folder in ("sessions", "site", "oauth"):
        assert ["COPY", f"mcp/{folder}/", f"./mcp/{folder}/"] in copies, folder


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


def test_image_py_refuses_a_run_form_it_does_not_know():
    image = _image_py()
    for rest in ("cp -r a b", "go build -race -o out ./pkg", "cd x && sha256sum -c m", "sha256sum -c /abs/m"):
        try:
            image.run_form(rest)
        except SystemExit:
            continue
        raise AssertionError(f"accepted {rest!r}")
