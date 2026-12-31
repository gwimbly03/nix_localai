{ pkgs, cudaArchitecture ? null }:
# v1.2.0 lacks the nemochonk architecture. Serve the separately built UI via --path.
let
  rev = "43f93ee8f1614e5d9b8af3ffa3be8af5c21d8100";
  base = pkgs.llama-cpp.override {
    cudaSupport = true;
  };
in
base.overrideAttrs (old: {
  version = "unstable-2026-12-30";
  src = pkgs.fetchzip {
    name = rev;
    url = "https://codeload.github.com/ggml-org/llama.cpp/tar.gz/${rev}";
    extension = "tar.gz";
    hash = "sha256-tW00xhyvuAo3tzKYidZyPwUAm0qDFHgm4uFkj8Xq4IM=";
  };
  nativeBuildInputs = builtins.filter (p: !pkgs.lib.hasPrefix "npm" (pkgs.lib.getName p)) old.nativeBuildInputs;
  npmDeps = null;
  preConfigure = "";
  cmakeFlags = old.cmakeFlags ++ [
    "-DLLAMA_BUILD_UI=OFF"
    "-DLLAMA_USE_PREBUILT_UI=OFF"
    "-DLLAMA_BUILD_TESTS=OFF"
    "-DLLAMA_BUILD_COMMIT=43f93ee"
    "-DLLAMA_BUILD_NUMBER=0"
  ] ++ pkgs.lib.optional (cudaArchitecture != null) "-DCMAKE_CUDA_ARCHITECTURES=${cudaArchitecture}";
  doCheck = false;
  nativeCheckInputs = [];
})
