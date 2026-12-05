from schemas.audio_model import AudioConfig


class BotConfig:
    """The settings the bot reads at runtime, all taken from ``configs.json``."""

    def __init__(self, config_data: AudioConfig):
        self.FILE_FFMPEG_OPTIONS = config_data.file_ffmpeg_options
        self.HTTP_FFMPEG_OPTIONS = config_data.http_ffmpeg_options
        self.YDL_OPTIONS = config_data.yt_dlp_options
        self.AUDIO_TYPES = config_data.audio_types
        self.MAX_TRACK_SECONDS = config_data.max_track_seconds
        self.MAX_DOWNLOAD_BYTES = config_data.max_download_bytes
        self.MAX_FILE_SIZE = config_data.max_upload_bytes
        self.INACTIVITY_TIMER = config_data.inactivity_seconds
