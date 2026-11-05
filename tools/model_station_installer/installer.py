"""Single operator entry; delegate every model action to its canonical owner."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path, PurePosixPath

SERVICES = {
    "translator": "services/infrastructure/translator-service",
    "advance-screening": "services/discovery-engine/advance-screening",
    "deep-screening": "services/discovery-engine/deep-screening",
}
PATH_KEYS = {
    "AELEV_INFRASTRUCTURE_TRANSLATOR_DATABASE_SECRET_ROOT",
    "AELEV_INFRASTRUCTURE_TRANSLATOR_TELEMETRY_SECRET_ROOT",
    "AELEV_DSS_MODEL_MODULE_TLS_ROOT",
    "AELEV_DSS_REMOTE_PROVIDER_SECRET_ROOT",
}


class InstallError(Exception):
    """A bounded message safe to display without exposing child output."""


def model_name(service: Path, owner: str) -> str:
    """Read a display projection from the model owner's canonical lock."""
    if owner == "translator":
        value = json.loads(
            (service / "translator.lock.json").read_text(encoding="utf-8")
        )["model"]
        return value.rsplit("/", 1)[-1].removesuffix("-GGUF")
    if owner == "advance-screening":
        models = json.loads((service / "model-lock.json").read_text(encoding="utf-8"))[
            "models"
        ]
        if len(models) != 1:
            raise InstallError(
                "Описание модели неоднозначно. Получите актуальный установочный комплект."
            )
        return models[0]["base_model"].rsplit("/", 1)[-1]
    if owner == "deep-screening":
        return json.loads(
            (service / "model-selection.json").read_text(encoding="utf-8")
        )["family_selection"]["primary_model_family"]
    raise InstallError("Не удалось прочитать описание модели.")


def private_connection(root: Path) -> None:
    """Provision only the newly issued installer folders, then check ACL drift."""
    if sys.platform != "win32":
        return
    marker = root / "_files/state/permissions.json"
    initialize = not marker.exists()
    script = """$ErrorActionPreference = 'Stop'
$sid = [Security.Principal.WindowsIdentity]::GetCurrent().User
$roots = @((Join-Path $env:DRP_INSTALL_PRIVATE_ROOT 'connection'), (Join-Path $env:DRP_INSTALL_PRIVATE_ROOT 'state'))
foreach ($root in $roots) {
  if (!(Test-Path -LiteralPath $root)) { continue }
  $items = @((Get-Item -LiteralPath $root -Force))
  if ((Split-Path $root -Leaf) -eq 'connection') { $items += @(Get-ChildItem -LiteralPath $root -Recurse -Force) }
  foreach ($item in $items) {
    if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'LINK' }
    $inherit = if ($item.PSIsContainer) { 'ContainerInherit, ObjectInherit' } else { 'None' }
    if ($env:DRP_INSTALL_PRIVATE_CREATE -eq '1') {
      $acl = Get-Acl -LiteralPath $item.FullName
      $acl.SetOwner($sid)
      $acl.SetAccessRuleProtection($true, $false)
      foreach ($existing in @($acl.Access)) { [void]$acl.RemoveAccessRuleSpecific($existing) }
      $rule = [Security.AccessControl.FileSystemAccessRule]::new($sid, 'FullControl', $inherit, 'None', 'Allow')
      $acl.AddAccessRule($rule)
      Set-Acl -LiteralPath $item.FullName -AclObject $acl
    } else {
      $acl = Get-Acl -LiteralPath $item.FullName
      $rules = @($acl.GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier]))
      if (!$acl.AreAccessRulesProtected -or $acl.GetOwner([Security.Principal.SecurityIdentifier]).Value -ne $sid.Value -or $rules.Count -ne 1 -or $rules[0].IdentityReference.Value -ne $sid.Value -or $rules[0].IsInherited -or $rules[0].AccessControlType -ne 'Allow' -or $rules[0].FileSystemRights -ne 'FullControl') { throw 'ACL' }
    }
  }
}
"""
    environment = {
        **{
            key: value
            for key, value in os.environ.items()
            if key.upper() != "PSMODULEPATH"
        },
        "DRP_INSTALL_PRIVATE_ROOT": str(root / "_files"),
        "DRP_INSTALL_PRIVATE_CREATE": "1" if initialize else "0",
    }
    result = subprocess.run(
        [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-EncodedCommand",
            base64.b64encode(script.encode("utf-16le")).decode(),
        ],
        env=environment,
        capture_output=True,
        timeout=30,
        check=False,
    )
    if result.returncode:
        raise InstallError(
            "Не удалось подтвердить закрытые права файлов подключения. Передайте комплект администратору."
        )
    if initialize:
        # This marker is not credential material; no later run repairs changed ACLs.
        marker.write_text('{"initialized":true}', encoding="utf-8")


def configured_env(root: Path, source: Path) -> Path:
    """Resolve issuer-relative secret folders without asking the operator to edit."""
    lines = []
    for line in source.read_text(encoding="utf-8").splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            key, value = line.split("=", 1)
            if key.strip() in PATH_KEYS:
                relative = (
                    value.strip().strip("\"'").replace("\\", "/").removeprefix("./")
                )
                if not safe_relative(relative):
                    raise InstallError(
                        "Подключение содержит непереносимый путь. Владелец должен пересобрать комплект."
                    )
                path = source.parent / relative
                if not path.is_dir() or any(
                    p.is_symlink() or p.is_junction() for p in (path, *path.parents)
                ):
                    raise InstallError(
                        "В комплекте отсутствуют файлы подключения. Получите готовую установочную папку заново."
                    )
                line = key.strip() + "=" + str(path.resolve())
        lines.append(line)
    destination = root / "_files/state/compute.env"
    content = "\n".join(lines) + "\n"
    if destination.exists() and destination.read_text(encoding="utf-8") != content:
        raise InstallError(
            "Подключение изменилось после установки. Автоматическое переключение запрещено; обратитесь к владельцу платформы."
        )
    if not destination.exists():
        destination.write_text(content, encoding="utf-8")
    return destination


def safe_relative(name: str) -> bool:
    path = PurePosixPath(name)
    return bool(name) and not (
        path.is_absolute()
        or ".." in path.parts
        or "\\" in name
        or ":" in name
        or path.as_posix() != name
        or any(ord(char) < 32 for char in name)
    )


def verify(root: Path) -> dict:
    manifest = json.loads((root / "_files/package.json").read_text(encoding="utf-8"))
    if (
        manifest.get("kind") != "WINDOWS_MODEL_STATION_INSTALLER"
        or manifest.get("owner") not in SERVICES
    ):
        raise InstallError(
            "Не удалось проверить владельца установки. Получите комплект заново."
        )
    for name, expected in manifest["files"].items():
        if not safe_relative(name):
            raise InstallError("В комплекте обнаружен недопустимый путь.")
        path = root / name
        if any(
            part.is_symlink() or part.is_junction() for part in (path, *path.parents)
        ):
            raise InstallError("Установка из папки со ссылками не поддерживается.")
        if (
            not path.is_file()
            or hashlib.sha256(path.read_bytes()).hexdigest() != expected
        ):
            raise InstallError(
                "Внутренние файлы отсутствуют или изменены. Получите комплект заново."
            )
    return manifest


def commands(root: Path, owner: str) -> list[tuple[str, list[str]]]:
    """Configuration is prepared by the issuer, never assembled by the operator."""
    service = root / "_files/payload/service"
    connection = root / "_files/connection"
    if owner == "advance-screening":
        request = connection / "compute-request.json"
        if not request.is_file() or request.is_symlink():
            raise InstallError(
                "Комплект ещё не подключён к платформе. Администратор должен выдать готовую установочную папку с подключением."
            )
        document = json.loads(request.read_text(encoding="utf-8"))
        if document.get("owner") != "advance-screening":
            raise InstallError("Подключение выдано для другой установки.")
        backend = document.get("plan", {}).get("compute", {}).get("backend")
        if backend not in {"cpu", "cuda"}:
            raise InstallError(
                "Подключение не соответствует вычислителю Windows. Нужен утверждённый CPU или NVIDIA профиль."
            )
        entry = str(service / "host-runtime/asc_host_container_compute.py")
        common = [
            sys.executable,
            entry,
            "--request",
            str(request),
            "--backend",
            backend,
            "--root",
            str(root / "_files/state/advance-compute"),
        ]
        return [
            (
                "Проверяю компьютер",
                [
                    sys.executable,
                    str(service / "host-runtime/asc_host_install.py"),
                    "doctor",
                    "--backend",
                    backend,
                ],
            ),
            ("Подготавливаю модель и подключение", [*common, "--no-start"]),
            ("Запускаю вычислительные процессы", common),
        ]
    env_file = connection / "compute.env"
    if not env_file.is_file() or env_file.is_symlink():
        raise InstallError(
            "Комплект ещё не подключён к платформе. Администратор должен выдать готовую установочную папку с подключением."
        )
    text = env_file.read_text(encoding="utf-8")
    if "REPLACE_WITH_" in text:
        raise InstallError(
            "Подключение не заполнено владельцем платформы. Редактировать внутренние файлы оператору не требуется."
        )
    if owner == "deep-screening":
        modes = [
            line.split("=", 1)[1].strip().strip("\"'")
            for line in text.splitlines()
            if "=" in line and line.split("=", 1)[0].strip() == "AELEV_DSS_COMPUTE_MODE"
        ]
        if modes == ["LOCAL_RELEASE"]:
            selection = json.loads((service / "model-selection.json").read_text())
            if not selection["provider_contract"]["admitted_release_digest"]:
                raise InstallError(
                    "Локальный модельный выпуск ещё не подготовлен владельцем. Эта установка пока недоступна."
                )
    env_file = configured_env(root, env_file)
    common = [sys.executable, str(service / "compute-runtime/station.py")]
    return [
        (label, [*common, action, "--env-file", str(env_file)])
        for label, action in (
            ("Проверяю компьютер и подключение", "doctor"),
            ("Загружаю вычислительный образ", "prepare"),
            ("Запускаю вычислительные процессы", "start"),
            ("Проверяю состояние процессов", "status"),
        )
    ]


def execute(arguments: list[str], directory: Path) -> None:
    # Canonical entry output may include private paths or configuration. It is
    # never printed or copied into the operator report by this front end.
    with tempfile.TemporaryFile() as output:
        result = subprocess.run(
            arguments, cwd=directory, stdout=output, stderr=output, check=False
        )
        output.seek(0)
        diagnostic = output.read(32768)
    if result.returncode:
        if b"DOCKER" in diagnostic and (
            b"REQUIRED" in diagnostic or b"not found" in diagnostic
        ):
            raise InstallError(
                "Docker Desktop пока не готов. Владелец компьютера должен установить и запустить Linux containers; затем откройте этот же установщик."
            )
        if b"REMOTE_DOCKER" in diagnostic:
            raise InstallError(
                "Выбран удалённый Docker. Для установки нужен локальный Docker Desktop этого компьютера."
            )
        raise InstallError(
            f"Этап не завершён (код {result.returncode}). Передайте администратору отчёт установки; повторного запуска модели не будет."
        )


def save_state(path: Path, value: dict) -> None:
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=".state-")
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


def install(root: Path, run=execute) -> str:
    manifest = verify(root)
    owner = manifest["owner"]
    title = model_name(root / "_files/payload/service", owner)
    print(f"Установка модели {title}\n", flush=True)
    state_root = root / "_files/state"
    state_root.mkdir(exist_ok=True)
    private_connection(root)
    stages = commands(root, owner)
    state = state_root / "installation.json"
    previous = json.loads(state.read_text(encoding="utf-8")) if state.exists() else {}
    if previous.get("phase") in {
        "STARTING",
        "START_UNCONFIRMED",
        "PROCESSES_INSTALLED",
    }:
        print(
            "Установка уже запускалась. Повторный старт автоматически не выполняется.",
            flush=True,
        )
        if owner != "advance-screening":
            run(stages[-1][1], root / "_files/payload/service")
        return previous["phase"]
    started = False
    for label, arguments in stages:
        starting = "start" in arguments or (
            owner == "advance-screening"
            and "--no-start" not in arguments
            and "doctor" not in arguments
        )
        phase = "STARTING" if starting or started else "PREPARING"
        save_state(state, {"owner": owner, "phase": phase, "step": label})
        print(label + "…", flush=True)
        try:
            run(arguments, root / "_files/payload/service")
        except (InstallError, OSError):
            save_state(
                state,
                {
                    "owner": owner,
                    "phase": "START_UNCONFIRMED"
                    if starting or started
                    else "PREPARATION_FAILED",
                    "step": label,
                },
            )
            raise
        # Keep the start barrier across the following read-only status step.
        if starting:
            started = True
            save_state(state, {"owner": owner, "phase": "STARTING", "step": label})
    save_state(state, {"owner": owner, "phase": "PROCESSES_INSTALLED"})
    print(
        "\nМодельный процесс установлен. Состояние подключения проверяется отдельно.",
        flush=True,
    )
    return "PROCESSES_INSTALLED"


@contextmanager
def exclusive_installation(root: Path):
    import msvcrt

    directory = root / "_files/state"
    directory.mkdir(exist_ok=True)
    with (directory / "installer.lock").open("a+b") as lock:
        if lock.tell() == 0:
            lock.write(b"0")
            lock.flush()
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as error:
            raise InstallError(
                "Установка уже открыта в другом окне. Дождитесь её завершения."
            ) from error
        try:
            yield
        finally:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    try:
        if sys.platform != "win32":
            raise InstallError("Этот файл предназначен для Windows.")
        root = Path(sys.argv[1]).resolve()
        verify(root)
        with exclusive_installation(root):
            install(root)
    except (InstallError, OSError, ValueError, KeyError, TypeError) as error:
        message = (
            str(error)
            if isinstance(error, InstallError)
            else "Не удалось прочитать установочный комплект. Передайте его администратору для проверки."
        )
        print("\n" + message, flush=True)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
