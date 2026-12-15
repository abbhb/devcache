"""Optional macOS test with a real uv, a configured volume and disposable caches."""
import contextlib
from pathlib import Path
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from devcache import App


def main():
    user = App()
    binary = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else user.launcher
    config = user.load()
    disk = config["disk"]
    mount = Path(user.disks.info(disk["uuid"])["MountPoint"])
    with tempfile.TemporaryDirectory(prefix="devcache-home-") as home_dir, \
            tempfile.TemporaryDirectory(prefix="devcache-test-", dir=mount) as volume_dir:
        home, volume = Path(home_dir).resolve(), Path(volume_dir)
        # Only expose uv during discovery. No user's cache, HOME or state is a cleanup target.
        (home / "bin").mkdir()
        (home / "bin/uv").symlink_to(user.real_path("uv"))
        env = dict(HOME=str(home), PATH=f"{home}/bin:/usr/bin:/bin", UV_OFFLINE="1",
                   UV_PYTHON_DOWNLOADS="never", DEVCACHE_STATE_DIR=str(home / "state"))
        app = App(home, state=home / "state", env=env)
        cfg = dict(config, tools=["uv"], mode="external", disk=dict(disk, root=volume.name))
        app.save(cfg)
        assert app.external_root(cfg, initialize=True) == volume
        internal, external = home / ".cache/uv", volume / "uv"
        internal.mkdir(parents=True)
        disposable = internal / "test-only"
        keep = external / "preserve"
        keep.write_text("ok")
        command = [str(binary), "--home", str(home)]

        def call(*args, ok=True):
            result = subprocess.run(command + list(args), env=env, cwd=home, text=True,
                                    capture_output=True, timeout=30)
            assert (result.returncode == 0) == ok, (args, result.stdout, result.stderr)
            return result.stdout if ok else result.stderr

        @contextlib.contextmanager
        def running(expected):
            ready = home / "ready"
            ready.unlink(missing_ok=True)
            script = ("import os, pathlib, time; p = pathlib.Path('ready'); "
                      "p.write_text(os.environ.get('UV_CACHE_DIR', 'default')); "
                      "\nfor _ in range(900):\n if not p.exists(): break\n time.sleep(.1)")
            proc = subprocess.Popen(command + ["run", "uv", "run", "--no-project", "--isolated",
                                               "--python", sys.executable, "python", "-c", script],
                                    cwd=home, env=env)
            try:
                for _ in range(300):
                    if proc.poll() is not None:
                        raise RuntimeError(f"uv exited early: {proc.returncode}")
                    if ready.exists() and ready.stat().st_size:
                        break
                    time.sleep(.05)
                assert ready.read_text() == expected, ready.read_text()
                yield proc.pid
            finally:
                ready.unlink(missing_ok=True)
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.terminate()
                    proc.wait(timeout=10)

        assert str(internal) in call("clean", "--dry-run")
        disposable.write_text("internal only")
        with running(str(external)) as pid:
            assert f"PID {pid}" in call("copy", ok=False)
            print(call("clean", "--yes").strip())
            assert not disposable.exists() and keep.read_text() == "ok"
            print("PASS: external uv remained active, internal cache removed, copy blocked")
        for mode in ("internal", "missing"):
            if mode == "internal":
                app.save(dict(cfg, mode="internal"))
            else:
                app.save(dict(cfg, disk=dict(cfg["disk"], uuid="00000000-0000-0000-0000-000000000000")))
            with running("default") as pid:
                disposable.write_text("keep while busy")
                app.save(cfg)  # Changing the preference must not release an active lock.
                message = call("clean", "--yes", ok=False)
                print(message.strip())
                assert f"PID {pid}" in message and str(home) in message and "run uv" in message
                assert disposable.read_text() == "keep while busy"
            call("clean", "--yes")
            assert not disposable.exists() and keep.read_text() == "ok"
            print(f"PASS: {mode} blocked cleanup until uv exited")


if __name__ == "__main__":
    main()
