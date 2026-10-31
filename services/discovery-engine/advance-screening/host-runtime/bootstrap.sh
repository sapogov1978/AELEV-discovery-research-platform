#!/bin/sh
set -eu
script_root=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
case $(uname -s) in
  Darwin)
    if ! command -v brew >/dev/null 2>&1; then
      echo 'APPROVED_HOMEBREW_REQUIRED' >&2
      exit 78
    fi
    if ! brew list --versions python@3.13 >/dev/null 2>&1; then
      if [ "${1:-install}" = doctor ]; then
        echo 'APPROVED_PYTHON_313_REQUIRED' >&2
        exit 78
      fi
      HOMEBREW_NO_AUTO_UPDATE=1 HOMEBREW_NO_ANALYTICS=1 HOMEBREW_NO_INSTALL_CLEANUP=1 brew install python@3.13
    fi
    native_python="$(brew --prefix python@3.13)/bin/python3.13"
    ;;
  Linux)
    native_python=$(command -v python3.13 || true)
    if [ -z "$native_python" ]; then
      echo 'APPROVED_PYTHON_313_REQUIRED' >&2
      exit 78
    fi
    ;;
  *) echo 'USE_NATIVE_WINDOWS_BOOTSTRAP_OR_SUPPORTED_HOST_OS' >&2; exit 78 ;;
esac
if [ "$#" -eq 0 ]; then set -- install; fi
if [ "${1:-}" = compute ]; then
  shift
  exec "$native_python" "$script_root/asc_host_container_compute.py" "$@"
fi
if [ "${1:-}" = control-egress ]; then
  shift
  exec "$native_python" "$script_root/asc_host_egress_binding.py" "$@"
fi
if [ "${1:-}" = control-deploy ]; then
  shift
  exec "$native_python" "$script_root/asc_host_control.py" --deploy "$@"
fi
if [ "${1:-}" = control-connect ]; then
  shift
  exec "$native_python" "$script_root/asc_host_control.py" --connect "$@"
fi
if [ "${1:-}" = control-recovery ]; then
  shift
  exec "$native_python" "$script_root/asc_host_control.py" "$@"
fi
if [ "${1:-}" = recovery ]; then
  shift
  exec "$native_python" "$script_root/asc_host_recovery.py" "$@"
fi
exec "$native_python" "$script_root/asc_host_install.py" "$@"
