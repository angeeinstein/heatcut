"""From STEP files and simple shapes to the path of the wire.

`SlicerService` is what the application uses. `to_job` turns its result into a job for the
machine controller. The modules, in the order the work passes through them:

- `step` reads STEP files, `shapes` makes wings and flat outlines
- `ruled` finds out how a straight wire can cut a body, `contours` pairs its outlines
- `kerf` makes room for the melted gap
- `route` joins all outlines to one path
- `foam_test` is the path of the test cut for a new foam
- `plan` places the part in the block, sets the pace and checks the result
"""

from heatcut.slicer.models import FoamTest, SliceRequest, SliceResult, StepFile, StepPart
from heatcut.slicer.plan import to_job
from heatcut.slicer.service import SlicerService
from heatcut.slicer.shapes import parse_airfoil

__all__ = [
    "FoamTest",
    "SliceRequest",
    "SliceResult",
    "SlicerService",
    "StepFile",
    "StepPart",
    "parse_airfoil",
    "to_job",
]
