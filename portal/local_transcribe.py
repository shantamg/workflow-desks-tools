# Review source
'local transcribe'

import sys
import wave
from pathlib import Path

import numpy as np
import sherpa_onnx


def main() -> None:
    model, wav = Path(sys.argv[1]), sys.argv[2]
    threads = int(sys.argv[3]) if len(sys.argv) > 3 else 2
    recognizer = sherpa_onnx.OfflineRecognizer.from_transducer(
        encoder=str(model / "encoder.int8.onnx"),
        decoder=str(model / "decoder.int8.onnx"),
        joiner=str(model / "joiner.int8.onnx"),
        tokens=str(model / "tokens.txt"),
        num_threads=threads,
        provider="cpu",
        model_type="nemo_transducer",
    )
    with wave.open(wav) as audio:
        rate = audio.getframerate()
        samples = np.frombuffer(audio.readframes(audio.getnframes()), dtype="<i2").astype(np.float32) / 32768
    texts = []
    for piece in pieces(samples, rate):
        stream = recognizer.create_stream()
        stream.accept_waveform(rate, piece)
        recognizer.decode_stream(stream)
        texts.append(stream.result.text.strip())
    print(" ".join(t for t in texts if t))


def pieces(samples, rate, most=60, look=10, frame=0.1):

    start, n, hop = 0, len(samples), int(rate * frame)
    while start < n:
        end = start + most * rate
        if end >= n:
            yield samples[start:]
            return
        lo = end - look * rate
        window = samples[lo:end]
        energy = np.add.reduceat(window * window, np.arange(0, len(window), hop))
        cut = lo + int(np.argmin(energy)) * hop + hop // 2
        yield samples[start:cut]
        start = cut


if __name__ == "__main__":
    main()
