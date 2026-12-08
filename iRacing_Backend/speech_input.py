"""Small PCM quality measurements; no audio, device identity or file storage."""
SAMPLE_RATE = 16000
RMS_THRESHOLD = .003
WINDOW_MS = 20
MIN_ACTIVE_MS = 120


def analyze_signal(samples):
    import numpy as np
    values = np.asarray(samples, dtype=np.float32).reshape(-1)
    count = len(values)
    if not 0 < count <= SAMPLE_RATE * 10 or not np.isfinite(values).all():
        return {'gate': 'invalid_signal'}
    block_size = SAMPLE_RATE * WINDOW_MS // 1000
    squares = values.astype(np.float64) ** 2
    whole = float(np.sqrt(np.mean(squares)))
    full = count // block_size
    blocks = list(np.sqrt(np.mean(squares[:full * block_size].reshape(full, block_size), axis=1))) if full else []
    lengths = [WINDOW_MS] * full
    if count % block_size:
        blocks.append(float(np.sqrt(np.mean(squares[full * block_size:]))))
        lengths.append((count % block_size) * 1000 / SAMPLE_RATE)
    consecutive = longest = active = 0.
    for rms, duration in zip(blocks, lengths):
        if rms >= RMS_THRESHOLD:
            consecutive += duration
            active += duration
            longest = max(longest, consecutive)
        else:
            consecutive = 0.
    # Preserve the original floor. Surrounding silence may only be overcome
    # by a sustained signal at that same floor; never amplify or trim PCM.
    gate = 'full_clip' if whole >= RMS_THRESHOLD else 'sustained_window' if longest >= MIN_ACTIVE_MS else 'below_threshold'
    return {'version': 1, 'sample_count': count, 'duration_ms': round(count * 1000 / SAMPLE_RATE, 3),
            'rms': round(whole, 8), 'peak': round(float(np.max(np.abs(values))), 8),
            'max_window_rms': round(float(max(blocks, default=0)), 8),
            'active_ms': round(active, 3), 'longest_active_ms': round(longest, 3),
            'zero_ratio': round(float(np.count_nonzero(values == 0) / count), 6),
            'clipped_ratio': round(float(np.count_nonzero(np.abs(values) >= 32767 / 32768) / count), 6),
            'threshold': RMS_THRESHOLD, 'window_ms': WINDOW_MS, 'minimum_active_ms': MIN_ACTIVE_MS,
            'gate': gate}
