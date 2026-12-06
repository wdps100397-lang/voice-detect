"""Independent feature evaluation and the existing combined-topic contract."""
from src.localization import direction


def switches(config):
    speaker = config.get("enable_speaker_recognition", True)
    localization = config.get("enable_localization", True)
    if not isinstance(speaker, bool) or not isinstance(localization, bool):
        raise ValueError("Feature switches must be JSON booleans")
    return speaker, localization


def evaluate(audio, rate, positions, recognizer, enable_speaker=True, enable_localization=True,
             speaker_error=None, localization_error=None, *, window_end_sample=None, speaker_history=None,
             level_locator=None, speech_turn=None):
    recognition = dict(status="disabled", user_id="")
    location = dict(status="disabled", azimuth_deg=None)
    if enable_speaker:
        try:
            if recognizer is None:
                raise ValueError(speaker_error or "Speaker recognition is unavailable")
            if window_end_sample is None:
                recognition = recognizer.identify(audio[0], rate)
            else:
                speaker_input = (speaker_history[:, -len(audio[0]):]
                                 if getattr(speaker_history, "ndim", 1) == 2 else audio[0])
                recognition, start = recognizer.identify_window(speaker_input, rate, window_end_sample,
                                                                 history=speaker_history)
                # Speech-level localization needs pre-speech audio to estimate the noise floor.
                if start and getattr(level_locator, "speech", None) is None:
                    audio = [track[start:] for track in audio]
        except Exception as error:
            recognition = dict(status="error", user_id="", reason=str(error))
    if enable_localization:
        try:
            if localization_error:
                raise ValueError(localization_error)
            if speech_turn is not None and speech_turn.previous_voice_end is not None:
                # A rolling window may still contain speech from before the current turn.
                start = max(0, speech_turn.previous_voice_end - (window_end_sample - len(audio[0])))
                if start:
                    audio = [track[start:] for track in audio]
            location = level_locator(audio) if level_locator is not None else direction(audio, rate, positions)
        except Exception as error:
            location = dict(status="error", azimuth_deg=None, reason=str(error))
    return recognition, location


def combined_identity(recognition, location, timestamp):
    if location["status"] != "ok" or recognition["status"] not in ("recognized", "unknown", "disabled"):
        return None
    return dict(user_id=recognition["user_id"], location="", azimuth_deg=location["azimuth_deg"],
                timestamp=timestamp, source="voice_detect")
