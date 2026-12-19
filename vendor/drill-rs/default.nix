{
python3Packages,
  lib,
  rustPlatform,
  maturin,
  openssl,
  pkg-config,
}:

python3Packages.buildPythonPackage rec {
  pname = "drill-rs";
  version = "0.1.0";

  src = lib.cleanSource ./.;

  format = "pyproject";

  nativeBuildInputs = [
    rustPlatform.cargoSetupHook
    maturin
    rustPlatform.maturinBuildHook
    pkg-config
  ];

  buildInputs = [
    openssl
  ];

  cargoDeps = rustPlatform.fetchCargoVendor {
    src = src;
    hash = "sha256-KAIsgEeDKdM0vkecJ+1Uhk8yyqjLMzKw3UQnu5WpesA=";
  };

  doCheck = false;

  meta = with lib; {
    description = "drill-rs, drilling the kernel with rust";
  };
}

