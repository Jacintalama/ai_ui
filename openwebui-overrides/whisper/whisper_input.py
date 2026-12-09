"""Prepare a private, mono 16 kHz waveform for local faster-whisper."""

import logging
import re

import numpy as np
from faster_whisper.audio import decode_audio


def whisper_language(language, supported):
    """Map a locale with a script or region to the recognizer's base code."""
    if language:
        tag = re.fullmatch(
            r"([a-z]{2,3})(?:-[a-z]{4})?(?:-[a-z]{2}|-[0-9]{3})?",
            language.strip().lower(),
        )
        if tag and tag[1] in supported:
            return tag[1]
    return language


def _browser_language(header, supported):
    preferred, highest = None, 0.0
    for item in (header or "").split(","):
        match = re.fullmatch(
            r"\s*([a-z0-9*-]+)\s*(?:;\s*q\s*=\s*(0(?:\.[0-9]{0,3})?|1(?:\.0{0,3})?))?\s*",
            item, flags=re.IGNORECASE,
        )
        if match:
            weight = float(match[2] or "1")
            if weight > highest:
                preferred, highest = match[1], weight
    return whisper_language(preferred, supported)


def _token_score(segments):
    total, token_count = 0.0, 0
    for segment in segments:
        if segment.text.strip():
            count = len(segment.tokens)
            total += segment.avg_logprob * count
            token_count += count
    return total / token_count if token_count else None


def transcribe_dictation(model, audio, *, language, accept_language, multilingual, **options):
    language = whisper_language(language, model.supported_languages)
    options["multilingual"] = multilingual
    segments, info = model.transcribe(audio, language=language, **options)
    if (language or multilingual or not accept_language or info.duration > 30
            or info.language_probability >= 0.65 or len(info.all_language_probs or ()) < 2):
        return segments, info

    # For one Whisper window the detector returns probabilities in rank order.
    contender, probability = info.all_language_probs[1]
    if (probability < max(0.25, info.language_probability / 2)
            or contender != _browser_language(accept_language, model.supported_languages)):
        return segments, info

    original = list(segments)
    original_score = _token_score(original)
    if original_score is not None:
        try:
            retry, retry_info = model.transcribe(audio, language=contender, **options)
            retry = list(retry)
            retry_score = _token_score(retry)
            if retry_score is not None and retry_score >= original_score + 0.15:
                return retry, retry_info
        except Exception:
            logging.getLogger(__name__).warning("Optional Whisper language retry failed", exc_info=True)
    return original, info


def prepare_whisper_input(file_path):
    audio = decode_audio(file_path)
    # Measure 20 ms frames. The gain is constant across the clip, so pauses
    # and breaths retain their level relative to the surrounding speech.
    samples_per_frame = 320
    full_frames = audio.size // samples_per_frame
    if full_frames < 5:
        return audio
    frames = audio[:full_frames * samples_per_frame].reshape(-1, samples_per_frame)
    rms = np.sqrt(np.einsum("ij,ij->i", frames, frames) / samples_per_frame)
    # Exclude the estimated background and fluctuations below -75 dBFS.
    # A click or steady noise alone should never cause a boost.
    threshold = max(np.percentile(rms, 10) * 2, 10 ** (-75 / 20))
    active = rms[rms > threshold]
    if active.size < 5:
        return audio
    soft, strong = np.percentile(active, [20, 90])
    if strong < 1.5 * soft:
        return audio

    # Whisper already recognizes soft dictation. Only raise speech whose
    # stronger frames fall below -48 dBFS; cap gain at +15 dB and preserve
    # headroom even when a loud transient lands in the last partial frame.
    peak = max(float(audio.max()), -float(audio.min()))
    gain = min(10 ** (-48 / 20) / strong, 10 ** (15 / 20), 0.95 / peak)
    if gain > 1:
        audio *= gain
    return audio
