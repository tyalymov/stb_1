"""Pure functions from a stored capture to numbers worth looking at.

Nothing here touches the file system or the store: every analyzer takes a
:class:`~longpole.model.Capture` and returns a frozen result. The command layer
loads the capture, the exporters render the result.
"""

from __future__ import annotations
