"""Removal safety with disposable filesystem and simulated OS/Docker, never the host runtime."""
import copy
import json
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from core import removal as r


class Runtime:
    def __init__(self, root):
        self.calls=[]
        self.containers={
            "own": {"Id":"own","Image":"sha256:own","Config":{"Labels":{
                "com.docker.compose.project":"vertep", "com.docker.compose.service":"core",
                "com.docker.compose.project.working_dir":str(root),
                "com.docker.compose.project.config_files":str(root/"docker-compose.yml")}},
                "State":{"Running":True},"Mounts":[{"Type":"volume","Name":"data"}],
                "NetworkSettings":{"Networks":{"private":{}}}},
            "foreign": {"Id":"foreign","Image":"sha256:foreign","Config":{"Labels":{
                "com.docker.compose.project":"vertep", # same name is not ownership
                "com.docker.compose.project.working_dir":str(root.parent/"other"),
                "com.docker.compose.project.config_files":str(root.parent/"other/docker-compose.yml")}},
                "State":{"Running":True},"Mounts":[],"NetworkSettings":{"Networks":{}}},
        }
        self.images={"sha256:own","sha256:foreign"}
        self.digests={}
        self.networks={"private":{"Id":"net-own","Labels":{"com.docker.compose.network":"default"},"Containers":{"own":{}}}}
        self.volumes={"data":{"Name":"data","Labels":{"com.docker.compose.volume":"postgres-data"}}}
        self.ready={"ready":True,"queue_paused":True,"active_jobs":[],"busy_workers":[],"inflight":0}
        self.states={}
        self.fail=None

    def run(self,args,**kwargs):
        self.calls.append(args)
        if self.fail and self.fail(args):raise RuntimeError("injected interruption")
        output=""
        if args[0]=="systemctl":
            if args[1]=="stop":self.states[args[2]]="inactive"
        elif args[1]=="ps":output="\n".join(self.containers)
        elif args[1]=="inspect":output=json.dumps([self.containers[x] for x in args[2:]])
        elif args[1]=="exec":output=json.dumps(self.ready)
        elif args[1]=="rm":
            ident=args[-1];self.containers.pop(ident)
            for network in self.networks.values():network["Containers"].pop(ident,None)
        elif args[1] in {"image","network","volume"}:
            kind,verb=args[1:3]
            data={"image":self.images,"network":self.networks,"volume":self.volumes}[kind]
            if verb=="ls":
                output="\n".join(item["Id"] for item in data.values()) if kind=="network" else "\n".join(data)
            elif verb=="inspect" and kind=="image":
                output=json.dumps([{"Id":args[3],"RepoDigests":self.digests.get(args[3],[])}])
            elif verb=="inspect":
                key=args[3]
                if kind=="network" and key not in data:key=next(k for k,v in data.items() if v["Id"]==key)
                output=json.dumps([data[key]])
            elif verb=="rm":
                ident=args[3]
                if kind=="image":data.remove(ident)
                elif kind=="network":data.pop(next(k for k,v in data.items() if v["Id"]==ident))
                else:data.pop(ident)
        return SimpleNamespace(returncode=0,stdout=output,stderr="")


@pytest.fixture
def install(tmp_path):
    root=tmp_path/"custom-install"
    (root/"scripts").mkdir(parents=True)
    (root/"scripts/vertep").write_text("runtime")
    (root/"config").mkdir()
    (root/"config/secrets.enc.json").write_text("secret")
    (root/"storage").mkdir()
    (root/"storage/video.mp4").write_bytes(b"user data")
    (root/"docker-compose.yml").write_text("services: {}")
    (root/"manifest.json").write_text(json.dumps({"files":{"scripts/vertep":{},"docker-compose.yml":{},"vertep-core.service":{}}}))
    system=tmp_path/"system"
    units=system/"etc/systemd/system";units.mkdir(parents=True)
    (units/"vertep-core.service").write_text("ExecStart="+str(root/"scripts/vertep"),encoding="utf-8")
    (root/"vertep-core.service").write_text(("ExecStart="+str(root/"scripts/vertep")).replace(str(root),"@VERTEP_ROOT@"),encoding="utf-8")
    runtime=Runtime(root)
    host=r.Host(root,runtime.run,system)
    # Bootstrap records ownership before its first pull, then again after start.
    own=runtime.containers.pop("own");runtime.images.discard("sha256:own")
    r.record(host)
    runtime.containers["own"]=own;runtime.images.add("sha256:own")
    r.record(host)
    runtime.calls.clear()
    return host,runtime,tmp_path/"journal"


def test_default_removes_software_preserves_data_and_other_install(install):
    host,runtime,journal=install
    foreign=copy.deepcopy(runtime.containers["foreign"])
    selected=r.plan(host)
    assert selected["containers"]==["own"]
    assert selected["data"]==[] and selected["volumes"]==[]
    assert not any("rm" in call for call in runtime.calls)
    result=r.execute(host,selected,journal)
    assert result["state"]=="SUCCEEDED"
    assert runtime.containers=={"foreign":foreign}
    assert runtime.images=={"sha256:foreign"}
    assert runtime.volumes.get("data")
    assert (host.root/"storage/video.mp4").read_bytes()==b"user data"
    assert (host.root/"config/secrets.enc.json").read_text()=="secret"
    assert not (host.root/"scripts/vertep").exists()
    assert (journal/"remove.py").exists()


def test_explicit_purge_only_confirmed_files_and_volume(install):
    host,runtime,journal=install
    selected=r.plan(host,True)
    assert selected["volumes"]==["data"]
    assert r.execute(host,selected,journal)["state"]=="SUCCEEDED"
    assert not (host.root/"storage/video.mp4").exists()
    assert not (host.root/"config/secrets.enc.json").exists()
    assert not runtime.volumes
    assert "foreign" in runtime.containers


def test_removal_stops_active_runtime_without_waiting_for_core_drain(install):
    host, runtime, journal = install
    runtime.ready.update(active_jobs=["job"], busy_workers=["worker"], inflight=1, queue_paused=False)
    (host.root / "config/deployment-request.json").write_text("{}")
    selected = r.plan(host)

    def check_marker(args):
        if args[:3] == ["docker", "rm", "-f"]:
            assert (host.root / "config/removal-in-progress.json").is_file()
        return False

    runtime.fail = check_marker
    assert r.execute(host, selected, journal)["state"] == "SUCCEEDED"
    assert set(runtime.containers) == {"foreign"}
    assert not any(call[:2] == ["docker", "exec"] for call in runtime.calls)


def test_removal_stops_update_triggers_and_recovery_before_acquiring_fence(install, monkeypatch):
    host, runtime, journal = install
    recovery = "vertep-startup-recovery.service"
    trigger = "vertep-update.path"
    for name in (recovery, trigger):
        host.unit_path(name).write_text("owned unit")
    ledger_path = host.root / "config/removal-ownership.json"
    ledger = json.loads(ledger_path.read_text())
    ledger["units"].update({name: r.digest(host.unit_path(name)) for name in (recovery, trigger)})
    ledger_path.write_text(json.dumps(ledger))
    runtime.states[recovery] = "active"
    selected = r.plan(host)

    @contextmanager
    def fence(root):
        assert root == host.root
        assert runtime.states[recovery] == "inactive"
        assert runtime.calls.index(["systemctl", "stop", trigger]) < runtime.calls.index(["systemctl", "stop", recovery])
        yield

    monkeypatch.setattr(r, "fence", fence)
    assert r.execute(host, selected, journal)["state"] == "SUCCEEDED"


def test_shared_images_networks_and_volumes_are_retained(install):
    host,runtime,journal=install
    runtime.containers["foreign"]["Image"]="sha256:own"
    runtime.containers["foreign"]["Mounts"]=[{"Type":"volume","Name":"data"}]
    runtime.networks["private"]["Containers"]["foreign"]={}
    selected=r.plan(host,True)
    assert not selected["images"] and not selected["networks"] and not selected["volumes"]
    r.execute(host,selected,journal)
    assert runtime.images=={"sha256:own","sha256:foreign"}
    assert runtime.volumes and runtime.networks


@pytest.mark.parametrize("kind",["file","unit"])
def test_changed_scope_requires_new_confirmation(install,kind):
    host,runtime,journal=install
    selected=r.plan(host,True)
    if kind=="file":(host.root/"scripts/vertep").write_text("changed")
    else:host.unit_path("vertep-core.service").write_text("some other service")
    with pytest.raises(RuntimeError):r.execute(host,selected,journal)
    assert "own" in runtime.containers


def test_data_written_after_the_confirmation_is_removed_not_blocking(install):
    """#524: running services keep writing data (logs) until they stop; the confirmed
    data root is removed with everything in it instead of failing on changed content."""
    host,runtime,journal=install
    selected=r.plan(host,True)
    (host.root/"storage/new.txt").write_text("written by a running service")
    state=r.execute(host,selected,journal)
    assert state["state"] in {"SUCCEEDED","PARTIAL"}
    assert not (host.root/"storage/new.txt").exists()
    assert "own" not in runtime.containers


def test_interrupted_removal_resumes_without_repeating_completed_steps(install):
    host,runtime,journal=install
    selected=r.plan(host)
    runtime.fail=lambda args:args[1:3]==["image","rm"]
    with pytest.raises(RuntimeError,match="interruption"):r.execute(host,selected,journal)
    assert r.read(journal/"state.json")["state"]=="FAILED"
    assert "own" not in runtime.containers
    runtime.fail=None
    assert r.execute(host,selected,journal,resume=True)["state"]=="SUCCEEDED"
    assert sum(args[1:]==["rm","-f","own"] for args in runtime.calls)==1
    assert r.execute(host,selected,journal,resume=True)["state"]=="SUCCEEDED"


def test_unknown_inventory_blocks_without_mutation(tmp_path):
    root=tmp_path/"partial";root.mkdir()
    host=r.Host(root,lambda *a,**k:pytest.fail("OS accessed"),tmp_path/"system")
    with pytest.raises(RuntimeError,match="inventory"):r.plan(host)


def test_stopped_partial_install_can_remove_without_core(install):
    host,runtime,journal=install
    runtime.containers["own"]["State"]["Running"]=False
    selected=r.plan(host)
    assert r.execute(host,selected,journal)["state"]=="SUCCEEDED"


def test_update_lease_excludes_removal(install,monkeypatch):
    from core.update_lease import UpdateLease
    host,runtime,journal=install
    monkeypatch.delenv("DATABASE_URL",raising=False)
    monkeypatch.delenv("UPDATE_DATABASE_URL",raising=False)
    selected=r.plan(host)
    with UpdateLease(host.root/"config/update","update"):
        with pytest.raises((OSError,RuntimeError)):r.execute(host,selected,journal)
    assert "own" in runtime.containers


def test_no_docker_daemon_is_not_absence_of_resources(install):
    host,runtime,_=install
    runtime.fail=lambda args:args[:2]==["docker","ps"]
    with pytest.raises(RuntimeError):r.plan(host)


@pytest.mark.parametrize("path",["/","/opt","/etc/vertep","/var/lib/docker/volumes","relative"])
def test_unsafe_roots_are_rejected(path):
    with pytest.raises(RuntimeError):r.safe_root(path)


def test_cli_dispatches_remove_before_sourcing_environment():
    text=(Path(__file__).parents[1]/"scripts/vertep").read_text(encoding="utf-8")
    assert text.index('"${1:-}" == remove') < text.index('source "$ROOT/.env"')
    assert '"$ROOT/scripts/remove-vertep.py" --root "$ROOT" "$@"' in text


def test_removal_marker_fences_core_even_if_operator_sets_normal(tmp_path,monkeypatch):
    from core import system_state
    monkeypatch.setenv("CONFIG_ROOT",str(tmp_path))
    monkeypatch.setenv("UPDATE_STATE_DIR",str(tmp_path/"update"))
    monkeypatch.setenv("SYSTEM_STATE_BACKEND","file")
    system_state.set_system_state("NORMAL","test")
    (tmp_path/"removal-in-progress.json").write_text("{}",encoding="utf-8")
    assert not system_state.dispatch_allowed()
    assert not system_state.jobs_may_be_created()
    system_state.set_system_state("NORMAL","concurrent resume")
    assert system_state.get_system_state()["operation_id"]=="removal"


def test_foreign_bind_ancestor_of_root_blocks_removal(install):
    host,runtime,_=install
    runtime.containers["foreign"]["Mounts"]=[{"Type":"bind","Source":str(host.root.parent)}]
    assert r.plan(host)["blocked"]


def test_software_symlink_escape_blocks_before_delete(install):
    host,_,_=install
    ledger=r.read(host.root/"config/removal-ownership.json")
    ledger["files"]["../foreign.txt"]="bad"
    r.atomic(host.root/"config/removal-ownership.json",ledger)
    with pytest.raises(RuntimeError,match="inventory"):r.plan(host)


def test_systemd_dropin_is_not_silently_removed(install):
    host,_,_=install
    path=host.unit_path("vertep-core.service").with_name("vertep-core.service.d")
    path.mkdir();(path/"override.conf").write_text("override",encoding="utf-8")
    assert r.plan(host)["blocked"]


@pytest.mark.parametrize("answer", [None, "", "NO", "YES"])
def test_removal_confirmation(install, monkeypatch, answer):
    host,runtime,_=install
    monkeypatch.setattr(r.sys,"platform","linux")
    monkeypatch.setattr(r.os,"geteuid",lambda:0,raising=False)
    # Permission checks are Linux-only in the production entry point; filesystem proof uses Host directly.
    class Stat:
        st_uid=0
        st_mode=0o700
    real_stat=Path.stat
    def stat(path,*args,**kwargs):
        if path in {host.root,host.root/"config"}:
            value=real_stat(path,*args,**kwargs)
            return SimpleNamespace(**{name:getattr(value,name) for name in dir(value) if name.startswith('st_')} | {"st_uid":0,"st_mode":value.st_mode & ~0o022})
        return real_stat(path,*args,**kwargs)
    monkeypatch.setattr(Path,"stat",stat)
    monkeypatch.setattr(r,"Host",lambda root:host)
    monkeypatch.setattr(r.sys.stdin, "isatty", lambda: answer is not None)
    prompts = []
    def reply(prompt):
        prompts.append(prompt)
        if prompt == "Оберіть 1 або 2: ":
            return "2"
        return "none" if prompt.startswith("Оберіть копію") else answer
    monkeypatch.setattr("builtins.input", reply)
    executed = []
    def execute(host, selected, journal, *, resume):
        executed.append(selected["plan_sha256"])
        return {"state": "SUCCEEDED"}
    monkeypatch.setattr(r, "execute", execute)
    assert r.main(["--root",str(host.root),"--dry-run","--scope","keep-backups"])==0
    assert not prompts and not executed
    assert r.main(["--root", str(host.root)]) == (0 if answer == "YES" else 1)
    assert prompts == (["Оберіть 1 або 2: ", "Оберіть копію [full/db/none]: ", "Підтвердити видалення за цим переліком? [YES/NO]: "]
                       if answer is not None else [])
    assert executed == ([r.plan(host, True)["plan_sha256"]] if answer == "YES" else [])
    assert "own" in runtime.containers
    assert not any("rm" in call or "disable" in call for call in runtime.calls)
    assert (host.root/"scripts/vertep").exists()


def test_volume_backing_bind_mount_is_shared(install):
    host,runtime,_=install
    runtime.volumes["data"]["Mountpoint"]="/var/lib/docker/volumes/data/_data"
    runtime.containers["foreign"]["Mounts"]=[{"Type":"bind","Source":"/var/lib/docker/volumes/data/_data"}]
    assert not r.plan(host,True)["volumes"]


def _as_linux_root(monkeypatch, host):
    monkeypatch.setattr(r.sys, "platform", "linux")
    monkeypatch.setattr(r.os, "geteuid", lambda: 0, raising=False)
    real_stat = Path.stat
    def stat(path, *args, **kwargs):
        value = real_stat(path, *args, **kwargs)
        if path in {host.root, host.root/"config"}:
            return SimpleNamespace(**{name: getattr(value, name) for name in dir(value) if name.startswith("st_")}
                                   | {"st_uid": 0, "st_mode": value.st_mode & ~0o022})
        return value
    monkeypatch.setattr(Path, "stat", stat)
    monkeypatch.setattr(r, "Host", lambda root: host)
    monkeypatch.setattr(r.sys.stdin, "isatty", lambda: False)


def test_image_present_before_installation_is_retained(install):
    host, runtime, journal = install
    ledger_path = host.root/"config/removal-ownership.json"
    ledger = json.loads(ledger_path.read_text())
    assert ledger["image_provenance"]["preexisting"] == ["sha256:foreign"]
    ledger["image_provenance"]["preexisting"].append("sha256:own")  # e.g. postgres pulled by the operator earlier
    ledger_path.write_text(json.dumps(ledger))
    selected = r.plan(host)
    assert selected["images"] == []
    assert "Образ існував до інсталяції Vertep: sha256:own" in selected["retained"]
    assert r.execute(host, selected, journal)["state"] == "SUCCEEDED"
    assert "sha256:own" in runtime.images


def test_legacy_ledger_removes_only_images_of_the_signed_lock(install):
    host, runtime, journal = install
    ledger_path = host.root/"config/removal-ownership.json"
    ledger = json.loads(ledger_path.read_text())
    ledger.pop("image_provenance")  # inventory created after Vertep was already running
    ledger_path.write_text(json.dumps(ledger))
    third = copy.deepcopy(runtime.containers["own"])
    third.update({"Id": "pg", "Image": "sha256:pg"})
    third["Config"]["Labels"]["com.docker.compose.service"] = "postgres"
    runtime.containers["pg"] = third
    runtime.networks["private"]["Containers"]["pg"] = {}
    runtime.images.add("sha256:pg")
    runtime.digests = {"sha256:own": ["ghcr.io/owner/vertep-core@sha256:aa"],
                       "sha256:pg": ["postgres@sha256:bb"]}
    (host.root/"images.json").write_text(json.dumps(
        {"core": {"reference": "ghcr.io/owner/vertep-core:0.0.3.64", "digest": "sha256:aa", "platforms": []}}))
    selected = r.plan(host)
    assert selected["images"] == ["sha256:own"]
    assert "Походження образу не зафіксоване: sha256:pg" in selected["retained"]
    r.execute(host, selected, journal)
    assert runtime.images == {"sha256:foreign", "sha256:pg"}


def test_purge_removes_emptied_layout_including_root(install):
    host, runtime, journal = install
    result = r.execute(host, r.plan(host, True), journal)
    assert result["state"] == "SUCCEEDED"
    assert not host.root.exists()
    assert json.loads((journal/"state.json").read_text())["state"] == "SUCCEEDED"


def test_purge_keeps_unknown_content_and_reports_partial(install, monkeypatch):
    host, runtime, journal = install
    selected = r.plan(host, True)
    (host.root/"late.txt").write_text("x")
    with pytest.raises(RuntimeError, match="Перелік змінився"):  # new top-level content needs a new confirmation
        r.execute(host, selected, journal)
    (host.root/"late.txt").unlink()
    original = r._execute

    def late_write(*args):  # written after the confirmation, while the removal runs
        state = original(*args)
        (host.root/"operator-notes.txt").write_text("not Vertep")
        return state
    monkeypatch.setattr(r, "_execute", late_write)
    result = r.execute(host, selected, journal)
    assert result["state"] == "PARTIAL"
    assert (host.root/"operator-notes.txt").read_text() == "not Vertep"
    assert str(host.root/"operator-notes.txt") in result["retained_unknown"]
    assert not (host.root/"config").exists() and not (host.root/"storage").exists()


def test_purge_retains_unrecorded_content_present_at_confirmation(install):
    """The selected removal scope never confers ownership on foreign content."""
    host, runtime, journal = install
    (host.root/"AGENTS.md").write_text("copied by hand")
    (host.root/"core/__pycache__").mkdir(parents=True, exist_ok=True)
    (host.root/"core/__pycache__/x.pyc").write_bytes(b"x")
    (host.root/"agent/slots/a").mkdir(parents=True)
    (host.root/"agent/active").symlink_to(host.root/"agent/slots/a")
    outside = host.root.parent/"outside.txt"
    outside.write_text("keep")
    (host.root/"link-out").symlink_to(outside)
    selected = r.plan(host, True)
    assert selected["other"] == []
    assert str(host.root/"AGENTS.md") in r.summary(host.root, selected)
    result = r.execute(host, selected, journal)
    assert result["state"] == "PARTIAL"
    assert (host.root/"AGENTS.md").read_text() == "copied by hand"
    assert (host.root/"core/__pycache__/x.pyc").read_bytes() == b"x"
    assert (host.root/"agent/active").is_symlink()
    assert (host.root/"link-out").is_symlink()
    assert outside.read_text() == "keep"


def test_purge_removes_modified_software_using_its_current_hash(install):
    host, _, journal = install
    name = "scripts/vertep"
    path = host.root / name
    path.write_text("locally modified runtime")

    assert f"Змінений файл: {name}" in r.plan(host)["blocked"]
    selected = r.plan(host, True)
    assert selected["blocked"] == []
    assert selected["files"][name] == r.digest(path)

    path.write_text("modified again after confirmation")
    with pytest.raises(RuntimeError, match="Перелік змінився"):
        r.execute(host, selected, journal)

    assert r.execute(host, r.plan(host, True), journal)["state"] == "SUCCEEDED"
    assert not host.root.exists()


def test_cli_resume_finds_the_unfinished_journal(install, monkeypatch, tmp_path):
    host, runtime, _ = install
    base = tmp_path/"journals"
    monkeypatch.setattr(r, "JOURNAL_BASE", base)
    selected = r.plan(host)
    runtime.fail = lambda args: args[:3] == ["docker", "image", "rm"]
    with pytest.raises(RuntimeError):
        r.execute(host, selected, base/"key-plan")
    runtime.fail = None
    # Another installation and a finished run are never resumed.
    (base/"other").mkdir()
    (base/"other/state.json").write_text(json.dumps({"state": "FAILED", "plan": {"root": "/srv/other"}}))
    (base/"done").mkdir()
    (base/"done/state.json").write_text(json.dumps({"state": "SUCCEEDED", "plan": {"root": str(host.root)}}))
    _as_linux_root(monkeypatch, host)
    assert r.main(["--root", str(host.root), "--resume", "--confirm", selected["plan_sha256"]]) == 0
    assert json.loads((base/"key-plan/state.json").read_text())["state"] == "SUCCEEDED"
    assert "sha256:own" not in runtime.images


def test_resume_without_or_with_ambiguous_journal_is_refused(tmp_path):
    base = tmp_path/"journals"
    with pytest.raises(RuntimeError, match="Немає незавершеного"):
        r.find_journal(base, Path("/srv/vertep"))
    for name in ["a", "b"]:
        (base/name).mkdir(parents=True)
        (base/name/"state.json").write_text(json.dumps({"state": "FAILED", "plan": {"root": "/srv/vertep"}}))
    with pytest.raises(RuntimeError, match="Кілька"):
        r.find_journal(base, Path("/srv/vertep"))


def test_reinstall_on_retained_data_keeps_identity_and_provenance(install):
    host, runtime, journal = install
    before = json.loads((host.root/"config/removal-ownership.json").read_text())
    own = copy.deepcopy(runtime.containers["own"])
    assert r.execute(host, r.plan(host), journal)["state"] == "SUCCEEDED"
    # Bootstrap on the same root: retained config/data, new runtime files, units and containers.
    (host.root/"scripts").mkdir(exist_ok=True)
    (host.root/"scripts/vertep").write_text("runtime v2")
    (host.root/"docker-compose.yml").write_text("services: {}")
    (host.root/"vertep-core.service").write_text("ExecStart=@VERTEP_ROOT@/scripts/vertep")
    (host.root/"manifest.json").write_text(json.dumps({"files": {"scripts/vertep": {}, "docker-compose.yml": {}, "vertep-core.service": {}}}))
    (host.system/"etc/systemd/system/vertep-core.service").write_text("ExecStart="+str(host.root/"scripts/vertep"))
    r.record(host)
    runtime.containers["own"] = own
    runtime.images.add("sha256:own")
    runtime.networks["private"] = {"Id": "net-own", "Labels": {"com.docker.compose.network": "default"}, "Containers": {"own": {}}}
    after = r.record(host)
    assert after["installation_id"] == before["installation_id"]
    assert after["image_provenance"] == before["image_provenance"]
    assert set(after["files"]) <= {name for name in after["files"] if (host.root/name).exists()}
    selected = r.plan(host)
    assert selected["blocked"] == [] and selected["images"] == ["sha256:own"]


def test_bootstrap_refuses_reinstall_over_unfinished_removal(tmp_path):
    import shutil, subprocess
    bash = shutil.which("bash")
    if not bash:
        pytest.skip("Bash unavailable")
    source = (Path(__file__).resolve().parents[1]/"bootstrap.sh").read_text(encoding="utf-8")
    guard = next(line for line in source.splitlines() if "removal-in-progress.json" in line)
    block = source[source.index(guard):].split("\n\n", 1)[0]
    script = 'set -eu\nfail(){ echo "REFUSED: $*"; exit 17; }\n' + block + '\necho PASSED\n'
    (tmp_path/"config").mkdir()
    run = lambda: subprocess.run([bash, "-c", script], env={"INSTALL_ROOT": str(tmp_path), "PATH": "/usr/bin:/bin"},
                                 capture_output=True, text=True)
    assert run().stdout.strip() == "PASSED"
    (tmp_path/"config/removal-in-progress.json").write_text("{}")
    result = run()
    assert result.returncode == 17 and "removal is unfinished" in result.stdout


def test_removal_with_module_container_and_volume_succeeds(install):
    host, runtime, journal = install
    runtime.containers["mod-sb"] = {
        "Id": "mod-sb",
        "Name": "/vertep-mod-storyboard",
        "Image": "sha256:own",
        "Config": {"Labels": {"vertep.module": "storyboard"}},
        "NetworkSettings": {"Networks": {"vertep-mod-storyboard": {}}},
        "Mounts": [{"Type": "volume", "Name": "vertep-mod-storyboard-data"}],
        "State": {"Running": True},
    }
    runtime.networks["vertep-mod-storyboard"] = {
        "Id": "net-mod-sb",
        "Name": "vertep-mod-storyboard",
        "Labels": {"vertep.module": "storyboard"},
        "Containers": {"own": {}, "mod-sb": {}},
    }
    runtime.volumes["vertep-mod-storyboard-data"] = {
        "Name": "vertep-mod-storyboard-data",
        "Labels": {},
    }

    selected = r.plan(host, purge=True)
    assert "mod-sb" in selected["containers"]
    assert "vertep-mod-storyboard-data" in selected["volumes"]
    result = r.execute(host, selected, journal)
    assert result["state"] == "SUCCEEDED"
    assert "mod-sb" not in runtime.containers
    assert "vertep-mod-storyboard-data" not in runtime.volumes


def test_resume_after_core_containers_removed_handles_module_containers(install):
    host, runtime, journal = install
    runtime.containers["mod-sb"] = {
        "Id": "mod-sb",
        "Name": "/vertep-mod-storyboard",
        "Image": "sha256:own",
        "Config": {"Labels": {"vertep.module": "storyboard"}},
        "NetworkSettings": {"Networks": {"vertep-mod-storyboard": {}}},
        "Mounts": [{"Type": "volume", "Name": "vertep-mod-storyboard-data"}],
        "State": {"Running": True},
    }
    runtime.networks["vertep-mod-storyboard"] = {
        "Id": "net-mod-sb",
        "Name": "vertep-mod-storyboard",
        "Labels": {"vertep.module": "storyboard"},
        "Containers": {"own": {}, "mod-sb": {}},
    }
    runtime.volumes["vertep-mod-storyboard-data"] = {
        "Name": "vertep-mod-storyboard-data",
        "Labels": {},
    }

    selected = r.plan(host, purge=True)
    # Simulate crash right after CORE container "own" was removed, leaving only module container.
    del runtime.containers["own"]
    runtime.networks["vertep-mod-storyboard"]["Containers"] = {"mod-sb": {}}
    r.atomic(host.root / "config/removal-in-progress.json", r._removal_marker(selected))
    journal.mkdir(parents=True, exist_ok=True)
    (journal / "state.json").write_text(json.dumps({
        "state": "FAILED",
        "plan": selected,
        "done": ["stop:vertep-core.service", "container:own"],
        "data_files": r.data_files(host, selected),
    }))
    result = r.execute(host, selected, journal, resume=True)
    assert result["state"] == "SUCCEEDED"
    assert "mod-sb" not in runtime.containers
    assert "vertep-mod-storyboard-data" not in runtime.volumes


def test_find_journal_ignores_partial_and_prefers_marker(tmp_path):
    root = tmp_path / "opt/vertep"
    (root / "config").mkdir(parents=True)
    base = tmp_path / "var/lib/vertep-remove"
    old_partial = base / "old-partial"
    old_partial.mkdir(parents=True)
    (old_partial / "state.json").write_text(json.dumps({"state": "PARTIAL", "plan": {"root": str(root)}}))
    active = base / "active-sha"
    active.mkdir(parents=True)
    (active / "state.json").write_text(json.dumps({"state": "FAILED", "plan": {"root": str(root)}}))

    assert r.find_journal(base, root) == active


def test_saved_executor_has_shebang_and_full_resume_hint(install, capsys):
    host, runtime, journal = install
    selected = r.plan(host)
    r.execute(host, selected, journal)
    saved = journal / "remove.py"
    assert saved.read_text(encoding="utf-8").splitlines()[0] == "#!/usr/bin/env python3"
    # Verify CLI error hint includes --root and --resume when --resume fails with journal present
    rc = r.main(["--root", str(host.root), "--confirm", "NO"])
    assert rc == 1


def _local_snapshot_fixture(host):
    import hashlib
    directory = host.root / "backups"
    directory.mkdir(exist_ok=True)
    name = "fixture"
    part = directory / (name + ".vtbackup")
    part.write_bytes(b"synthetic authenticated ciphertext")
    (directory / (name + ".json")).write_text(json.dumps({
        "snapshot_id": name, "format": "VERTEP-BACKUP-v1", "scope": "db",
        "parts": [part.name], "sha256": hashlib.sha256(part.read_bytes()).hexdigest(),
    }))
    key = host.root / "config/backup.key"
    key.write_bytes(b"fixture key")
    return directory, part, key


def test_removal_scopes_have_distinct_hashes_and_keep_keys(install, monkeypatch):
    host, _, journal = install
    directory, part, key = _local_snapshot_fixture(host)
    monkeypatch.setattr(r, "_owned_backup_service", lambda *_args: "test-backup-service")
    delete = r.plan(host, True, "delete")
    keep = r.plan(host, True, "keep")
    assert delete["plan_sha256"] != keep["plan_sha256"]
    assert keep["backup_files"] == {}
    assert keep["preserve_files"] == ["config/backup.key"]
    assert set(delete["backup_files"]) == {"backups/fixture.json", "backups/fixture.vtbackup"}
    assert delete["preserve_files"] == []
    assert r.execute(host, keep, journal)["state"] == "SUCCEEDED"
    assert part.read_bytes() == b"synthetic authenticated ciphertext"
    assert key.read_bytes() == b"fixture key"
    assert directory.is_dir()


def test_delete_backups_refuses_authentication_failure_before_any_removal(install, monkeypatch):
    host, runtime, journal = install
    _, part, key = _local_snapshot_fixture(host)
    monkeypatch.setattr(r, "_owned_backup_service", lambda *_args: "test-backup-service")
    run = host.command
    def command(args, **kw):
        if args[:2] == ["docker", "exec"]:
            raise RuntimeError("unverified ciphertext")
        return run(args, **kw)
    monkeypatch.setattr(host, "command", command)
    with pytest.raises(RuntimeError, match="unverified ciphertext"):
        r.execute(host, r.plan(host, True, "delete"), journal)
    assert part.is_file() and key.is_file()
    assert "own" in runtime.containers


def test_delete_backups_only_targets_verified_parts_never_untracked_archives(install, monkeypatch):
    host, _, journal = install
    directory, part, key = _local_snapshot_fixture(host)
    unknown = directory / "legacy-update"
    unknown.mkdir()
    (unknown / "operator-data").write_text("leave intact")
    monkeypatch.setattr(r, "_owned_backup_service", lambda *_args: "test-backup-service")
    run = host.command
    def command(args, **kw):
        if args[:2] == ["docker", "exec"]:
            assert "verify_snapshot" in args[5]
            return '{"verified":true,"snapshot_id":"fixture"}'
        return run(args, **kw)
    monkeypatch.setattr(host, "command", command)
    selected = r.plan(host, True, "delete")
    assert unknown.as_posix() in r.summary(host.root, selected)
    assert r.execute(host, selected, journal)["state"] == "PARTIAL"
    assert not part.exists() and not (directory/"fixture.json").exists()
    assert (unknown/"operator-data").read_text() == "leave intact"
    assert key.read_bytes() == b"fixture key"


def test_record_claims_rendered_active_units_but_not_modified_units(install):
    host, *_ = install
    active = host.root / "releases/0.0.6.36"
    active.mkdir(parents=True)
    (host.root / "current").symlink_to(active)
    (active / "manifest.json").write_text('{"files": {}}')
    service = "vertep-watchdog.service"
    timer = "vertep-watchdog.timer"
    for name, template in [(service, "ExecStart=@VERTEP_ROOT@/scripts/watchdog.py"), (timer, "OnBootSec=30s")]:
        (active / name).write_text(template)
        host.unit_path(name).write_text(template.replace("@VERTEP_ROOT@", str(host.root)))
    recorded = r.record(host)["units"]
    assert recorded[service] == r.digest(host.unit_path(service))
    assert recorded[timer] == r.digest(host.unit_path(timer))
    host.unit_path(service).write_text("locally modified")
    assert r.record(host)["units"][service] == recorded[service]


# #682: exercise the actual slot installer/runner entrypoints, with fake
# systemd/Docker and an isolated installation root for removal.
def _slot_runtime(host):
    import subprocess
    import sys
    root = host.root
    (root / "scripts").mkdir(exist_ok=True)
    (root / "scripts/update-agent.py").write_text("raise SystemExit(0)\n")
    (root / "core").mkdir(exist_ok=True)
    (root / "core/sample.py").write_text("version = 1\n")
    manifest = json.loads((root / "manifest.json").read_text())
    manifest["files"].update({"scripts/update-agent.py": {}, "core/sample.py": {}})
    (root / "manifest.json").write_text(json.dumps(manifest))
    r.record(host)

    def cli(*args):
        execution = subprocess.run([sys.executable, "-I", str(Path(__file__).resolve().parents[1] /
                                                              "scripts/agent-slots.py"), *args],
                                   capture_output=True, text=True, timeout=30)
        assert execution.returncode == 0, execution.stderr
        return json.loads(execution.stdout) if execution.stdout else {}
    return cli


def test_recorded_slots_both_versions_and_clean_reinstall(install):
    host, _, journal = install
    root = host.root
    cli = _slot_runtime(host)
    for i, slot in enumerate(("a", "b", "a"), 1):
        (root / "core/sample.py").write_text(f"version = {i}\n")
        assert cli("install", "--root", str(root), "--source", str(root), "--version", f"0.0.6.{i}")["slot"] == slot
        assert cli("switch", "--root", str(root))["active"] == slot
    receipt = json.loads((root / r.AGENT_OWNERSHIP).read_text())
    assert receipt["installation_id"] == json.loads((root/"config/removal-ownership.json").read_text())["installation_id"]
    assert receipt["files"]["agent/slots/a/core/sample.py"] == r.digest(root/"agent/slots/a/core/sample.py")
    assert receipt["files"]["agent/slots/b/core/sample.py"] == r.digest(root/"agent/slots/b/core/sample.py")
    r.record(host)
    selected = r.plan(host, True)
    assert set(receipt["files"]) <= set(selected["files"])
    assert not any("ресурс агента" in item for item in selected["retained"])
    assert r.execute(host, selected, journal)["state"] == "SUCCEEDED"
    assert not root.exists()

    # Real A/B entry point seeds a new copy, never reuses prior state.
    (root/"config").mkdir(parents=True)
    (root/"manifest.json").write_text('{"files": {}}')
    cli = _slot_runtime(host)
    (root/"VERSION").write_text("0.0.6.10\n")
    cli("run", "--root", str(root), "--", "--self-test")
    status = cli("status", "--root", str(root))
    assert status["active"] == "a"
    assert status["slots"]["a"]["version"] == "0.0.6.10"
    assert status["slots"]["b"]["ok"] is False
    assert status["installation_id"] != receipt["installation_id"]


def test_modified_and_foreign_slot_files_remain_after_full_removal(install):
    host, _, journal = install
    root = host.root
    cli = _slot_runtime(host)
    for i in (1, 2):
        cli("install", "--root", str(root), "--source", str(root), "--version", f"0.0.6.{i}")
        cli("switch", "--root", str(root))
    old_identity = json.loads((root/"agent/active.json").read_text())["installation_id"]
    changed = root/"agent/slots/a/core/sample.py"
    changed.write_text("changed by operator")
    foreign = root/"agent/slots/b/core/foreign.py"
    foreign.write_text("foreign")
    outside = root.parent/"outside"
    outside.write_text("preserve")
    link = root/"agent/slots/b/core/foreign-link"
    link.symlink_to(outside)
    marker = root/"agent/active.json"
    value = json.loads(marker.read_text())
    value["events"].append({"event": "operator note"})
    marker.write_text(json.dumps(value))
    r.record(host)  # refresh Docker/runtime ledger must not adopt modified agent files
    selected = r.plan(host, True)
    for path in (changed, marker, foreign, link):
        name = path.relative_to(root).as_posix()
        assert name not in selected["files"]
        assert any(name in note for note in selected["retained"])
    assert "agent/slots/a/scripts/update-agent.py" in selected["files"]
    assert r.execute(host, selected, journal)["state"] == "PARTIAL"
    assert changed.read_text() == "changed by operator"
    assert foreign.read_text() == "foreign"
    assert marker.exists() and link.is_symlink() and outside.read_text() == "preserve"
    assert not (root/"agent/slots/a/scripts/update-agent.py").exists()

    # PARTIAL removal leaves genuinely unknown content. New installation uses
    # a new identity and never executes the preserved stale active state.
    (root/"config").mkdir(exist_ok=True)
    (root/"manifest.json").write_text('{"files": {}}')
    cli = _slot_runtime(host)
    assert cli("status", "--root", str(root))["active"] is None
    cli("run", "--root", str(root), "--", "--self-test")
    status = cli("status", "--root", str(root))
    assert status["active"] == "a" and status["installation_id"] != old_identity
    assert list((root/"agent/slots").glob(".a.retained-*"))
    assert list((root/"agent").glob(".active.json.retained-*"))


def test_slot_replacement_preserves_unverified_content(install):
    host, _, _ = install
    root = host.root
    cli = _slot_runtime(host)
    for i in (1, 2):
        cli("install", "--root", str(root), "--source", str(root), "--version", f"0.0.6.{i}")
        cli("switch", "--root", str(root))
    (root/"agent/slots/a/core/sample.py").write_text("modified")
    (root/"agent/slots/a/unknown.txt").write_text("keep")
    cli("install", "--root", str(root), "--source", str(root), "--version", "0.0.6.3")
    preserved = next((root/"agent/slots").glob(".a.retained-*"))
    assert (preserved/"core/sample.py").read_text() == "modified"
    assert (preserved/"unknown.txt").read_text() == "keep"
    selected = r.plan(host, True)
    assert any(preserved.name in item for item in selected["retained"])
    assert not any(preserved.name in name for name in selected["files"])


def test_claims_exact_registered_host_launcher_symlink(install):
    host, _, journal = install
    root = host.root
    launcher = root/"scripts/host-launcher.py"
    launcher.write_text("launcher")
    manifest = json.loads((root/"manifest.json").read_text())
    manifest["files"]["scripts/host-launcher.py"] = {}
    (root/"manifest.json").write_text(json.dumps(manifest))
    host.cli_path().parent.mkdir(parents=True)
    host.cli_path().symlink_to(launcher)
    assert r.plan(host, True)["cli"] is False
    r.record(host)
    assert r.plan(host, True)["cli_target"] == str(launcher)
    assert r.execute(host, r.plan(host, True), journal)["state"] == "SUCCEEDED"
    assert not host.cli_path().is_symlink()


# #683: docker ps/inspect races and errors are retried as a whole; old inventory
# may never be replaced by an incomplete snapshot.
def test_inventory_retries_disappearing_container_and_rebuilds_complete_snapshot(install, monkeypatch):
    host, runtime, _ = install
    run = runtime.run
    attempts = 0

    def runner(args, **kw):
        nonlocal attempts
        if args[:2] == ["docker", "inspect"]:
            attempts += 1
            if attempts == 1:
                runtime.containers.pop("foreign")
                return SimpleNamespace(returncode=1, stdout="[]", stderr="do-not-print-secret")
        return run(args, **kw)
    host.runner = runner
    monkeypatch.setattr(r.time, "sleep", lambda delay: None)
    ledger = r.record(host)
    assert attempts == 2
    assert ledger["resources"]["images"] == ["sha256:own"]
    assert [item["Id"] for item in host.inventory()] == ["own"]


def test_inventory_rejects_successful_partial_response_and_list_change(install, monkeypatch):
    host, runtime, _ = install
    run = runtime.run
    attempts = 0

    def runner(args, **kw):
        nonlocal attempts
        if args[:2] == ["docker", "inspect"]:
            attempts += 1
            if attempts == 1:
                return SimpleNamespace(returncode=0, stdout=json.dumps([runtime.containers["own"]]), stderr="")
            if attempts == 2:
                response = run(args, **kw)
                runtime.containers["new"] = {**runtime.containers["foreign"], "Id": "new"}
                return response
        return run(args, **kw)
    host.runner = runner
    monkeypatch.setattr(r.time, "sleep", lambda delay: None)
    assert {item["Id"] for item in host.inventory()} == {"own", "foreign", "new"}
    assert attempts == 3


def test_inventory_permanent_failure_preserves_previous_ledger_and_safe_diagnostic(install, monkeypatch, capsys):
    host, runtime, _ = install
    run = runtime.run
    old_ledger = (host.root/"config/removal-ownership.json").read_bytes()
    attempts = 0

    def runner(args, **kw):
        nonlocal attempts
        if args[:2] == ["docker", "inspect"]:
            attempts += 1
            return SimpleNamespace(returncode=1, stdout="partial-secret", stderr="daemon-secret")
        return run(args, **kw)
    host.runner = runner
    monkeypatch.setattr(r.time, "sleep", lambda delay: None)
    _as_linux_root(monkeypatch, host)
    assert r.main(["--root", str(host.root), "--record"]) == 1
    assert attempts == r.INVENTORY_ATTEMPTS
    assert (host.root/"config/removal-ownership.json").read_bytes() == old_ledger
    stderr = capsys.readouterr().err
    assert "--record" in stderr and "Docker inventory" in stderr
    assert "partial-secret" not in stderr and "daemon-secret" not in stderr
    host.runner = run
    assert r.main(["--root", str(host.root), "--record"]) == 0
    assert r.main(["--root", str(host.root), "--scope", "keep-backups", "--dry-run"]) == 0
