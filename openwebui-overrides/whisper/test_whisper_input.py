import wave

import numpy as np
import pytest
from faster_whisper.audio import decode_audio

from whisper_input import prepare_whisper_input, whisper_language


def write_and_decode(tmp_path, samples):
    path = tmp_path / "dictation.wav"
    with wave.open(str(path), "wb") as wav:
        wav.setparams((1, 2, 16000, 0, "NONE", ""))
        wav.writeframes(np.rint(samples * 32767).astype("<i2").tobytes())
    original = decode_audio(str(path))
    before = path.read_bytes()
    prepared = prepare_whisper_input(str(path))
    assert path.read_bytes() == before
    return original, prepared


def syllables(level):
    t = np.arange(16000) / 16000
    envelope = np.maximum(0, np.sin(2 * np.pi * 3 * t))
    return level * envelope * np.sin(2 * np.pi * 180 * t)


def test_quiet_input_gets_one_bounded_gain_even_after_a_long_pause(tmp_path):
    signal = np.concatenate((np.zeros(16000 * 10), syllables(0.0008)))
    original, prepared = write_and_decode(tmp_path, signal)
    gain = prepared.max() / original.max()
    assert 2 < gain <= 5.624  # +15 dB maximum
    np.testing.assert_allclose(prepared, original * gain, rtol=1e-6)


@pytest.mark.parametrize("signal", [
    np.zeros(16000),  # digital silence
    np.random.default_rng(17).normal(0, 0.002, 16000),  # steady fan
    np.r_[np.zeros(16000), np.random.default_rng(1).normal(0, 0.002, 16000)],
    np.r_[np.zeros(16000), [0.05]],  # isolated click
    syllables(0.4),  # normal dictation
    syllables(0.012),  # softly spoken words still clear enough for Whisper
    syllables(0.00008),  # fluctuations at the recording floor
])
def test_non_speech_and_normal_input_reach_whisper_unchanged(tmp_path, signal):
    original, prepared = write_and_decode(tmp_path, signal)
    np.testing.assert_array_equal(prepared, original)


def test_quiet_input_with_a_loud_transient_keeps_peak_headroom(tmp_path):
    signal = np.r_[syllables(0.0008), [-0.97]]
    original, prepared = write_and_decode(tmp_path, signal)
    np.testing.assert_array_equal(prepared, original)


@pytest.mark.parametrize(("preference", "expected"), [
    (None, None),
    ("en", "en"),
    ("en-PH", "en"),
    ("EN-us", "en"),
    ("de-CH", "de"),
    ("zh-Hant-TW", "zh"),
    ("es-419", "es"),
    ("xx-ZZ", "xx-ZZ"),  # native error for an unsupported language
    ("en-", "en-"),
])
def test_native_language_or_supported_base_preserves_personal_choice(preference, expected):
    assert whisper_language(preference, ["de", "en", "es", "zh"]) == expected
