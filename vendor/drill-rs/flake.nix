{
  description = "A flake for making a pyo3 virtual environment with maturin and rust";
  inputs = {
    nixpkgs.url = "github:nixos/nixpkgs/nixos-26.05";
  };

  outputs =
    {
      self,
      nixpkgs,
      ...
    }:
    let
      eachSystem = nixpkgs.lib.genAttrs [
        "aarch64-darwin"
        "aarch64-linux"
        "x86_64-darwin"
        "x86_64-linux"
      ];
    in
    {
      packages = eachSystem (
        system:
        let
          pkgs = import nixpkgs {
            inherit system;
            config = { };
          };
        in
        {
          default = pkgs.callPackage ./default.nix { };
        }
      );

      devShells = eachSystem (
        system:
        let
          pkgs = import nixpkgs {
            inherit system;
            config = { };
          };

          pydriller = pkgs.python3Packages.buildPythonPackage rec {
            pname = "pydriller";
            version = "2.12";
            format = "wheel";

            src = pkgs.fetchurl {
              url = "https://files.pythonhosted.org/packages/py3/p/pydriller/pydriller-${version}-py3-none-any.whl";
              hash = "sha256-XWoyYnQx21unHIwpyISCULgq93qvrGGPONu7FzUIFFU=";
            };

            dependencies = with pkgs.python3Packages; [
              gitpython
              lizard
              pytz
              types-pytz
            ];

            doCheck = false;
          };

          pyrepositoryminer = pkgs.python3Packages.buildPythonPackage rec {
            pname = "pyrepositoryminer";
            version = "0.9.1";
            pyproject = true;

            src = pkgs.fetchurl {
              url = "https://files.pythonhosted.org/packages/e6/39/7cb34843c41185d6c7948dcaceb3819d36258de09886314d14689719ef84/pyrepositoryminer-${version}.tar.gz";
              hash = "sha256-EKEOOMKRYG04KXFkB/nXIOLZQS5pDYFmYxGpioYEFGY=";
            };

            build-system = [ pkgs.python3Packages.poetry-core ];

            postPatch = ''
              python -c '
              from pathlib import Path
              p = Path("pyrepositoryminer/metrics/main.py")
              p.write_text(p.read_text().replace(
                  "    @classmethod\n    @property\n    def name(cls) -> str:\n        return str(cls.__name__).lower()",
                  "    class _ClassName:\n        def __get__(self, obj, cls=None):\n            return str(cls.__name__).lower()\n    name: str = _ClassName()",
              ))
              '
            '';

            dependencies = with pkgs.python3Packages; [
              pygit2
              typer
              radon
              uvloop
            ];

            dontCheckRuntimeDeps = true;
            doCheck = false;
          };

          python = pkgs.python3.withPackages (
            ps: with ps; [
              pydriller
              pyrepositoryminer
              gitpython
              pygit2
              rich
              matplotlib
              pytest
            ]
          );
        in
        {
          default = pkgs.mkShell {
            packages = [
              pkgs.rustc
              pkgs.cargo

              pkgs.rustfmt
              pkgs.rust-analyzer

              pkgs.maturin
              pkgs.openssl
              pkgs.pkg-config

              pkgs.rassumfrassum
              python
              pkgs.ty
              pkgs.ruff
            ];

            shellHook = ''
              if [ ! -d .venv ] || [ ! -x .venv/bin/python ] || ! grep -q "include-system-site-packages = true" .venv/pyvenv.cfg 2>/dev/null || ! grep -q "${python}" .venv/pyvenv.cfg 2>/dev/null; then
                rm -rf .venv
                python -m venv --system-site-packages .venv
              fi
              source .venv/bin/activate
              maturin develop --release
            '';
          };
        }
      );
    };
}
