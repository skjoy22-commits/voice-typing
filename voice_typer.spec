# -*- mode: python ; coding: utf-8 -*-

block_cipher = None

a = Analysis(
    ['voice_typer.py'],
    pathex=[],
    binaries=[],
    datas=[('icon.ico', '.')],
    hiddenimports=['sounddevice', 'soundfile', 'pynput', 'pynput.keyboard',
                   'PIL', 'PIL.ImageDraw', 'numpy',
                   'pystray', 'pystray._win32'],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    # the offline Whisper stack (~200 MB) is excluded: it is weak in Bengali
    # and the app runs on Sarvam/Groq. "local" engine shows a clear hint.
    excludes=['faster_whisper', 'ctranslate2', 'onnxruntime', 'tokenizers',
              'av', 'hf_xet', 'huggingface_hub', 'torch', 'tqdm'],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)
pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=False,
    name='voice_typer',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon='icon.ico',
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='VoiceTyper',
)