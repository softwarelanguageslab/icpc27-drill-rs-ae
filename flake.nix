{
  description = "Artifacts for drill-rs";
  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-26.05";
    drill-rs = {
      url = "path:./vendor/drill-rs";
      inputs.nixpkgs.follows = "nixpkgs";
    };
  };

  outputs =
    {
      self,
      nixpkgs,
      drill-rs,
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
      devShells = eachSystem (
        system: {
          default = drill-rs.devShells.${system}.default.overrideAttrs (old: {
            shellHook = builtins.replaceStrings
              [ "maturin develop" ]
              [ "maturin develop -m vendor/drill-rs/Cargo.toml" ]
              old.shellHook;
          });
        }
      );
    };
}
