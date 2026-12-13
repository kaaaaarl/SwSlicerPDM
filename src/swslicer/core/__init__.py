"""Core of SwSlicerPDM (pure Python, no Qt).

- ``config``: JSON settings (``Settings``, ``load``)
- ``model``: BOM tree (``BomNode``) + flat items (``BomItem``), export options / results
- ``paths``: default output folder, the "never write into the vault" guard
- ``com``: pywin32 helpers (late binding)
- ``solidworks``: read-only BOM / configurations / custom properties + copy-export (STEP AP214)
- ``mesh``: STEP -> STL (pythonocc)
- ``classify``: PDM type code from the name, print / no-print decision
- ``manifest``: ``manifest.csv``
- ``slicer``: find Anycubic Slicer Next, open files in a new window
- ``jobs``: scan / export / open-in-slicer (blocking; run them off the GUI thread)
"""
