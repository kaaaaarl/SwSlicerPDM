"""STEP -> binary STL with pythonocc-core.

Why not SolidWorks' own STL export: its STL translator always exports the *active* document
(with the assembly active, ``part.Extension.SaveAs3("x.stl")`` writes one STL per assembly
component and no ``x.stl``). Making the part active would switch the user's window, which the
tool never does. So SolidWorks writes STEP (copy export) and the STL is tessellated from it here;
the part keeps exactly the STEP's coordinates.
"""

from __future__ import annotations

import math
from pathlib import Path

LINEAR_DEFLECTION_MM = 0.01     # chord error; 0.01 mm is far below a 0.4 mm nozzle
ANGULAR_DEFLECTION_DEG = 5.0    # finer (0.5 deg) costs ~100x the time for no printable gain


def step_to_stl(step: str, stl: str, linear: float = LINEAR_DEFLECTION_MM,
                angular_deg: float = ANGULAR_DEFLECTION_DEG) -> str:
    from OCC.Core.BRepMesh import BRepMesh_IncrementalMesh
    from OCC.Core.IFSelect import IFSelect_RetDone
    from OCC.Core.StlAPI import StlAPI_Writer
    from OCC.Core.STEPControl import STEPControl_Reader

    reader = STEPControl_Reader()
    if reader.ReadFile(str(step)) != IFSelect_RetDone:
        raise RuntimeError(f"{Path(step).name} nicht lesbar")
    reader.TransferRoots()
    shape = reader.OneShape()
    if shape is None or shape.IsNull():
        raise RuntimeError(f"keine Geometrie in {Path(step).name}")
    BRepMesh_IncrementalMesh(shape, linear, False, math.radians(angular_deg), True)
    writer = StlAPI_Writer()
    writer.SetASCIIMode(False)
    if not writer.Write(shape, str(stl)) or not Path(stl).exists():
        raise RuntimeError(f"STL-Export fehlgeschlagen für {Path(step).name}")
    return str(stl)
