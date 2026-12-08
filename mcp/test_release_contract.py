"""deploy/local/release-contract.sh gives try the beginner fish's data from
OBGL_PIRANHA_DATA and OBGL_STURGEON_DATA, read as the caller wrote them: a
path relative to the caller's directory works, though the script runs try
from elsewhere. Run on a copy of the script in a scratch repository, with a
stand-in go whose botcheck and try are small scripts, so it needs no
toolchain and takes a second."""

import os
import shutil
import subprocess

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")

# go env GOFLAGS answers empty; go build -o OUT PKG writes OUT: botcheck
# says abi 2 for a .wasm and refuses anything else, try says what it was
# given in -fish-data and plays a full field only with both fish's data.
GO = """#!/bin/bash
[ "$1" = env ] && exit 0
out= pkg=
while [ $# -gt 0 ]; do case $1 in -o) out=$2; shift 2;; -*) shift;; *) pkg=$1; shift;; esac; done
case $pkg in
*botcheck) printf '#!/bin/bash\ncase $1 in *.wasm) echo "abi 2";; *) exit 1;; esac\n' > "$out";;
*try) cat > "$out" <<'EOF'
#!/bin/bash
fd=
while [ $# -gt 0 ]; do case $1 in -fish-data) fd=$2; shift 2;; *) shift;; esac; done
for f in piranha/piranha.bin sturgeon/cfr6.bp; do
  [ -f "$fd/$f" ] || { echo "${f%%/*} is left out: it needs its data"; short=1; }
done
[ -n "${short:-}" ] && echo "not the beginner field" || echo "chairs: Bass, Piranha, Sturgeon, You, Archerfish, Stickleback"
echo "300 hands (stopped: cap), +0.0"
EOF
;;
*) : > "$out";;
esac
chmod +x "$out"
"""


def _repo(tmp_path):
    repo = tmp_path / "repo"
    for d in ("deploy/local", "poker/engine/sdk/example", "poker/arena/cmd/try", "poker/arena/cmd/botcheck",
              "poker/arena/testdata/guests/seats"):
        (repo / d).mkdir(parents=True)
        (repo / d / "keep").write_text("x")
    shutil.copy(os.path.join(ROOT, "deploy", "local", "release-contract.sh"), repo / "deploy" / "local")
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run(git[:3] + ["init", "-q"], check=True)
    subprocess.run(git + ["add", "-A"], check=True)
    subprocess.run(git + ["commit", "-q", "-m", "t"], check=True)
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    (bin_ / "go").write_text(GO)
    (bin_ / "go").chmod(0o755)
    data = tmp_path / "caller" / "fish"
    for d, f in (("piranha", "piranha.bin"), ("sturgeon", "cfr6.bp")):
        (data / d).mkdir(parents=True)
        (data / d / f).write_text("x")
    return repo, bin_


def _run(tmp_path, repo, bin_, **env):
    e = {k: v for k, v in os.environ.items() if not k.startswith("OBGL_")}
    e.update(env, PATH=f"{bin_}:{os.environ['PATH']}", GOENV="off", TMPDIR=str(tmp_path))
    return subprocess.run(["bash", str(repo / "deploy" / "local" / "release-contract.sh"), "HEAD", "HEAD"],
                          cwd=tmp_path / "caller", env=e, capture_output=True, text=True)


def test_fish_data_paths_relative_to_the_caller(tmp_path):
    repo, bin_ = _repo(tmp_path)
    r = _run(tmp_path, repo, bin_, OBGL_PIRANHA_DATA="fish/piranha", OBGL_STURGEON_DATA="./fish/sturgeon")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "(Bass, Piranha, Sturgeon, You, Archerfish, Stickleback)" in r.stdout and "left out" not in r.stdout, r.stdout


def test_without_fish_data_the_field_is_short_and_the_contract_holds(tmp_path):
    repo, bin_ = _repo(tmp_path)
    r = _run(tmp_path, repo, bin_)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "piranha is left out" in r.stdout and "not the beginner field" in r.stdout, r.stdout


def test_a_fish_data_path_without_its_file_is_refused(tmp_path):
    repo, bin_ = _repo(tmp_path)
    r = _run(tmp_path, repo, bin_, OBGL_PIRANHA_DATA="fish/sturgeon")
    assert r.returncode == 2 and "has no piranha.bin" in r.stderr, r.stdout + r.stderr
