"""Speaker diarization module — multi-speaker tagging for transcription.

Default: shadow mode (DIARIZATION_ENABLED=0) — no diarization, no effect on the
detector. Opt-in: DIARIZATION_ENABLED=1 + HUGGINGFACE_TOKEN for production use.
"""

from oncue.modules.diarizer.factory import get_diarizer
from oncue.modules.diarizer.protocol import DiarizerProtocol, SpeakerSegment

__all__ = ["DiarizerProtocol", "SpeakerSegment", "get_diarizer"]
