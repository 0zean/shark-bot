from pydantic import BaseModel, ConfigDict, Field


class YtDLP(BaseModel):
    """yt-dlp options taken from ``configs.json``.

    Unknown keys are an error: an option that is silently dropped looks configured but is not.
    """

    model_config = ConfigDict(extra="forbid")

    format: str = Field(description="yt-dlp format")
    noplaylist: bool = Field(description="Whether to allow playlist links or not")
    cookiefile: str = Field(description="Cookie file, relative to the project root unless absolute")
    source_address: str | None = Field(default=None, description="Local address to bind to (0.0.0.0 forces IPv4)")
    extractor_args: dict[str, dict[str, list[str]]] = Field(
        default_factory=dict, description="Per-extractor arguments, e.g. YouTube player clients"
    )


class AudioConfig(BaseModel):
    local_ffmpeg_options: dict[str, str]
    stream_ffmpeg_options: dict[str, str]
    yt_dlp_options: YtDLP
    audio_types: tuple[str, ...]
    max_track_seconds: int = Field(gt=0, description="Longest track that may be downloaded")
    max_download_bytes: int = Field(gt=0, description="Largest file yt-dlp may download")
