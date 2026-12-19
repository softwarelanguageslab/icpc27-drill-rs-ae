#!/usr/bin/env bash


_HAS_UV=0
if command -v uv &>/dev/null; then
    _HAS_UV=1
fi

if ! command -v maturin &>/dev/null; then
    echo "Error: maturin is not installed. Please install maturin to proceed." >&2
    exit 1
fi

function is_drillrs_installed() {
    installed=$(python3 -c "import drill_rs" 2>/dev/null || echo "not installed")
    return $([[ "$installed" == "not installed" ]] && echo 1 || echo 0)
}

function is_drillrs_release() {
    local so_path
    so_path=$(python3 -c "import drill_rs, pathlib; p = pathlib.Path(drill_rs.__file__).resolve().parent; print(next(p.glob('*.so'), ''))" 2>/dev/null || true)
    if [[ -z "$so_path" || ! -f "$so_path" ]]; then
        return 1
    fi
    if readelf -S "$so_path" 2>/dev/null | grep -q "\.debug_info"; then
        return 1
    fi
    return 0
}

function is_in_python_venv() {
    [[ -n "$VIRTUAL_ENV" ]] && return 0 || return 1
}

function is_in_nix() {
    [[ -n "$NIX_PATH" ]] && return 0 || return 1
}

function setup_venv() {
    if ! is_in_nix && ! is_in_python_venv; then
        echo "Creating virtual environment..."
        if [[ $_HAS_UV -eq 1 ]]; then
            uv venv .venv
        else
            python3 -m venv .venv
        fi
        source .venv/bin/activate
    fi

    if ! is_drillrs_installed; then
        echo "Installing drill-rs..."
        install_drillrs
    elif ! is_drillrs_release; then
        echo "drill-rs debug build detected. Rebuilding drill-rs in release mode..."
        install_drillrs
    fi
}

function install_drillrs() {
    maturin develop --release -m vendor/drill-rs/Cargo.toml
}
