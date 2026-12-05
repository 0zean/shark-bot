class TrackRejectedError(Exception):
    """A track was found but will not be played. The message is safe to show to the user."""
