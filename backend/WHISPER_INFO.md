# Whisper Setup - Free Open-Source Version

## Overview

This project uses **OpenAI's Whisper** - the **free, open-source** speech-to-text model. There are **NO API costs** - everything runs locally on your machine.

## Installation

The Whisper package is included in `requirements.txt`:

```bash
pip install openai-whisper
```

This will also install PyTorch (required dependency).

## How It Works

1. **Free & Open-Source**: Whisper is completely free to use
2. **Runs Locally**: All processing happens on your machine (no API calls)
3. **No Costs**: Zero API costs, zero usage limits
4. **Offline**: Works without internet connection (after initial model download)

## Model Sizes

Whisper offers different model sizes (larger = better accuracy but slower):

| Model | Size | Speed | Accuracy | Use Case |
|-------|------|-------|----------|----------|
| tiny | 39 MB | Fastest | Good | Quick transcriptions |
| base | 74 MB | Fast | Better | **Recommended default** |
| small | 244 MB | Medium | Very Good | Balanced |
| medium | 769 MB | Slow | Excellent | High accuracy needed |
| large | 1550 MB | Slowest | Best | Maximum accuracy |

**Default**: `base` (good balance of speed and accuracy)

## Configuration

Set the model in `backend/.env`:

```env
WHISPER_MODEL=base
```

## First Use

On first transcription, Whisper will automatically download the model:
- Model is cached locally (no re-download needed)
- First download may take a few minutes
- Subsequent uses are instant

## Supported Languages

Whisper supports 99+ languages automatically. It can:
- Auto-detect language
- Transcribe in original language
- Translate to English

## Usage in Code

```python
from app.services.whisper_service import whisper_service

# Transcribe audio
result = await whisper_service.transcribe_audio("path/to/audio.mp3")

print(result["text"])  # Full transcription
print(result["language"])  # Detected language
```

## Performance Tips

1. **Use smaller models** for faster processing (tiny, base)
2. **Specify language** if known (faster, more accurate):
   ```python
   result = await whisper_service.transcribe_audio(
       audio_path,
       language="it"  # Italian
   )
   ```
3. **Process in background** for long audio files
4. **Use GPU** if available (automatic with PyTorch)

## Troubleshooting

### Model Download Fails
- Check internet connection (needed for first download only)
- Model is cached in `~/.cache/whisper/`

### Slow Transcription
- Use smaller model (tiny or base)
- Specify language parameter
- Consider processing in background

### Out of Memory
- Use smaller model
- Process shorter audio segments
- Close other applications

## Cost Comparison

| Service | Cost |
|---------|------|
| **Whisper (this project)** | **FREE** ✅ |
| OpenAI Whisper API | $0.006/minute |
| Google Speech-to-Text | $0.006-$0.016/minute |
| AWS Transcribe | $0.024/minute |

**Savings**: With 100 hours of audio/month:
- Whisper (free): $0
- OpenAI API: $36/month
- Google: $36-$96/month
- AWS: $144/month

## References

- [Whisper GitHub](https://github.com/openai/whisper)
- [Whisper Paper](https://arxiv.org/abs/2212.04356)
- [Model Card](https://github.com/openai/whisper/blob/main/model-card.md)




