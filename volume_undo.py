from dataclasses import dataclass
from math import isclose, isfinite
from threading import Lock

from tool_outcome import ToolOutcome


@dataclass(frozen=True)
class _Change:
    device_id: str
    before: tuple[float, bool]
    after: tuple[float, bool]


def _state(endpoint):
    level = float(endpoint.GetMasterVolumeLevelScalar())
    muted = endpoint.GetMute()
    if not isfinite(level) or not 0 <= level <= 1 or muted not in (0, 1):
        raise ValueError('Audio device returned invalid volume state')
    return level, bool(muted)


def _matches(left, right):
    return isclose(left[0], right[0], rel_tol=0, abs_tol=0.000001) and left[1] == right[1]


def _device(get_device):
    device_id, endpoint = get_device()
    if not isinstance(device_id, str) or not device_id or len(device_id) > 1024:
        raise ValueError('Audio device has no bounded stable identity')
    return device_id, endpoint


class VolumeUndo:
    def __init__(self):
        self._lock = Lock()
        self._last = None

    def change(self, get_device, *, level=None, muted=None):
        with self._lock:
            try:
                device_id, endpoint = _device(get_device)
                before = _state(endpoint)
            except Exception as exc:
                self._last = None
                return ToolOutcome('failed', f'Cannot read audio device: {exc}')
            if self._last and (self._last.device_id != device_id
                               or not _matches(before, self._last.after)):
                self._last = None
            target = (level, False) if level is not None else (before[0], bool(muted))
            if level is not None:
                message = f'Volume set to {round(level * 100)}%.'
            else:
                message = 'Muted.' if muted else 'Unmuted.'
            previous, self._last = self._last, None
            try:
                endpoint.SetMute(int(target[1]), None)
                if level is not None:
                    endpoint.SetMasterVolumeLevelScalar(level, None)
                after = _state(endpoint)
                if not _matches(after, target):
                    return ToolOutcome('unverified', 'Volume change could not be verified; undo is unavailable.')
            except Exception as exc:
                return ToolOutcome('unverified', f'Volume change may be partial; undo is unavailable: {exc}')
            self._last = previous if _matches(before, after) else _Change(device_id, before, after)
            return message

    def restore(self, get_device):
        with self._lock:
            change, self._last = self._last, None
            if change is None:
                return ToolOutcome('failed', 'No volume change is available to undo in this session.')
            try:
                device_id, endpoint = _device(get_device)
                if device_id != change.device_id:
                    return ToolOutcome('failed', 'Audio device changed; volume undo refused.')
                if not _matches(_state(endpoint), change.after):
                    return ToolOutcome('failed', 'Volume or mute changed since Kestrel acted; undo refused.')
            except Exception as exc:
                return ToolOutcome('failed', f'Cannot check audio device; undo refused: {exc}')
            try:
                # Restore a muted target before increasing its level.
                if change.before[1]:
                    endpoint.SetMute(1, None)
                endpoint.SetMasterVolumeLevelScalar(change.before[0], None)
                endpoint.SetMute(int(change.before[1]), None)
                if not _matches(_state(endpoint), change.before):
                    return ToolOutcome('unverified', 'Volume restore requested, but its result could not be verified.')
            except Exception as exc:
                return ToolOutcome('unverified', f'Volume restore may be partial and cannot be retried: {exc}')
            return ToolOutcome('done', 'Restored the previous volume and mute settings.',
                               ('Read back the original volume and mute state on the same audio device.',))
