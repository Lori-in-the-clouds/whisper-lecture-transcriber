from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs, copy_metadata


root = Path(SPECPATH).parent
datas = [(str(root / name), name) for name in ("templates", "static", "assets")]
datas += collect_data_files("mlx", includes=["lib/*.metallib"])
datas += collect_data_files("mlx_whisper", includes=["assets/*"])
for distribution in ("huggingface_hub", "tiktoken", "mlx-whisper"):
    datas += copy_metadata(distribution)

analysis = Analysis(
    [str(root / "macos" / "desktop_server.py")],
    pathex=[str(root)],
    binaries=collect_dynamic_libs("mlx"),
    datas=datas,
    hiddenimports=[
        "transcribe", "mlx.core", "mlx.nn", "mlx._reprlib_fix",
        "huggingface_hub._snapshot_download", "tiktoken_ext.openai_public",
    ],
    excludes=["mlx_whisper.torch_whisper", "numba.np.ufunc.omppool", "torch", "torchaudio", "tkinter"],
)
# Keep the Python.org runtime as a dylib. Copying an embedded framework on
# macOS can attach Finder metadata to its symlinks and invalidate the bundle.
python_framework = "Python.framework/"
analysis.binaries = [
    (Path(name).name if name.startswith(python_framework) else name, source, kind)
    for name, source, kind in analysis.binaries
]
analysis.datas = [
    (name, source, kind) for name, source, kind in analysis.datas
    if not name.startswith(python_framework) and not (kind == "SYMLINK" and source.startswith(python_framework))
]
pyz = PYZ(analysis.pure)
exe = EXE(
    pyz, analysis.scripts, [], exclude_binaries=True, name="transcribo-backend",
    console=True, target_arch="arm64", upx=False,
)
collection = COLLECT(
    exe, analysis.binaries, analysis.datas, name="backend", upx=False,
)
bundle = BUNDLE(
    collection, name="Transcribo.app",
    bundle_identifier="io.github.lori-in-the-clouds.transcribo",
)
