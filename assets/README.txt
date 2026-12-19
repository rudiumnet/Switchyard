Switchyard icon files

  switchyard.png   256x256 transparent PNG -> window icon on every platform + the logo in the header
  switchyard.ico   multi-size Windows icon (16-256 px) -> title bar, taskbar and the built .exe

Both are generated from design/switchyard-icon-source.png (the original artwork with its white background removed).
To change the icon:  python tools/make_icon.py path/to/new-artwork.png   then rebuild with build_windows.bat.
Missing files are fine: the app simply runs without an icon.
