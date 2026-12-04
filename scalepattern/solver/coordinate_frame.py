"""Exact frozen physical frames; absent metadata retains legacy semantics."""
from fractions import Fraction
from decimal import Decimal

FRAME_LAST_INDEX = 128


def frame_record(extent_nm=None, target_dbu_nm='0.5'):
    result = {"schema": "absolute-coordinate-frame-v1", "lower_index": 0,
            "upper_index": FRAME_LAST_INDEX, "lower_nm": "0", "upper_nm": "1024",
            "axes": ["x", "y"], "export_transform": "identity"}
    if extent_nm is not None:
        extent = Decimal(str(extent_nm))
        dbu = Decimal(str(target_dbu_nm))
        if isinstance(extent_nm, bool) or not extent.is_finite() or extent <= 0 or not dbu.is_finite() or dbu <= 0:
            raise ValueError('coordinate frame extent and DBU must be finite and positive')
        result.update(schema='absolute-coordinate-frame-v2', upper_nm=format(extent, 'f'), target_dbu_nm=format(dbu, 'f'))
        frame_extent_dbu(target_dbu_nm, result)
    return result


def validate_frame_record(frame):
    if frame == frame_record():
        return
    if not isinstance(frame, dict) or set(frame) != set(frame_record()) | {'target_dbu_nm'}:
        raise ValueError('invalid configurable coordinate frame fields')
    expected = {**frame_record(), 'schema': 'absolute-coordinate-frame-v2',
                'upper_nm': frame.get('upper_nm'), 'target_dbu_nm': frame.get('target_dbu_nm')}
    if frame != expected or not all(isinstance(frame[k], str) for k in ['upper_nm', 'target_dbu_nm']):
        raise ValueError('invalid configurable coordinate frame identity')
    for key in ['upper_nm', 'target_dbu_nm']:
        value = Decimal(frame[key])
        if not value.is_finite() or value <= 0:
            raise ValueError('frame extent and DBU must be finite and positive')


def frame_extent_dbu(target_dbu_nm, frame=None):
    frame = frame_record() if frame is None else frame
    validate_frame_record(frame)
    dbu = Fraction(Decimal(str(target_dbu_nm)))
    if dbu <= 0:
        raise ValueError("frame target DBU must be positive")
    if frame['schema'] == 'absolute-coordinate-frame-v2' and dbu != Fraction(Decimal(frame['target_dbu_nm'])):
        raise ValueError('target DBU conflicts with frozen planning frame')
    value = Fraction(Decimal(frame['upper_nm'])) / dbu
    if value.denominator != 1:
        raise ValueError("coordinate frame must be exactly representable on target DBU")
    if 2 * value.numerator ** 2 > 2**63 - 1:
        raise ValueError('coordinate frame squared-distance domain exceeds signed 64-bit arithmetic')
    return value.numerator


def validate_frame_coordinates(coordinates, target_dbu_nm, frame=None):
    errors = []
    upper = frame_extent_dbu(target_dbu_nm, frame)
    if not isinstance(coordinates, dict):
        return ["coordinate frame: missing coordinates"]
    for axis in ("x", "y"):
        raw = coordinates.get(axis)
        if not isinstance(raw, dict):
            errors.append(f"coordinate frame: missing {axis} coordinates")
            continue
        values = {}
        for key, value in raw.items():
            try:
                index = int(key)
            except (ValueError, TypeError, OverflowError):
                errors.append(f"coordinate frame: invalid {axis} index")
                continue
            if isinstance(key, bool) or str(index) != str(key) or not 0 <= index <= FRAME_LAST_INDEX or index in values:
                errors.append(f"coordinate frame: invalid {axis} index")
            if type(value) is not int or not 0 <= value <= upper:
                errors.append(f"coordinate frame: {axis}[{key}] outside exact DBU bounds")
            else:
                values[index] = value
        if values.get(0) != 0 or values.get(FRAME_LAST_INDEX) != upper:
            errors.append(f"coordinate frame: {axis} endpoints must equal 0 and {upper} DBU")
        ordered = sorted(values)
        if any(values[b] <= values[a] for a, b in zip(ordered, ordered[1:])):
            errors.append(f"coordinate frame: {axis} index ordering is not strict")
    return errors
