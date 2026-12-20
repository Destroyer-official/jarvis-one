"""Load a separate stateful ONNX detector for each audio stream."""


def load_vad():
    from silero_vad import (
        VADIterator, collect_chunks, get_speech_timestamps, load_silero_vad,
        read_audio, save_audio,
    )

    return load_silero_vad(onnx=True), (
        get_speech_timestamps, save_audio, read_audio, VADIterator, collect_chunks,
    )
