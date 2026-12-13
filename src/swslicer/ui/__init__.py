"""German PySide6 UI of SwSlicerPDM.

- ``theme``: Fusion style, light ("hell", default) / dark ("dunkel") palette, spacing, fonts
- ``app``: ``main(argv)`` entry point (``--config``, ``--demo``, ``--selftest``, ``--screenshot``)
- ``main_window``: the window (source / configuration / Typ chips / tree / export / log)
- ``tree_model``: BOM tree model + filter/sort proxy
- ``runner``: worker threads (one per COM server: SolidWorks, PDM)
- ``services``: the outside world (SolidWorks, PDM, Outlook, Explorer) behind one class
- ``dialogs``: message boxes, table export, PDM diagnosis
- ``demo``: fake assembly + fake PDM for ``--demo``, screenshots and tests
"""
