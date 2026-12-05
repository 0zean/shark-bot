import logging
from random import choice

from utils.helper import PROJECT_ROOT

logger = logging.getLogger(__name__)

# Discord rejects nicknames longer than this.
MAX_NICKNAME_LENGTH = 32


class NameService:
    """Generate random nicknames using a list of first names and towns."""

    def __init__(self):
        try:
            self.names = [name.strip() for name in (PROJECT_ROOT / "firstnames.txt").read_text("utf-8").splitlines()]
            self.towns = [town.strip() for town in (PROJECT_ROOT / "towns.txt").read_text("utf-8").splitlines()]
        except FileNotFoundError as e:
            logger.error(f"Could not load required data files for NameService: {e}")
            self.names = ["Unknown"]
            self.towns = ["Nowhere"]

    def generate_random_nickname(self) -> str:
        """Generate a random nickname that Discord will accept.

        About 1% of name/town pairs are too long, so draw again when that happens.

        Returns:
            str: A random nickname of at most ``MAX_NICKNAME_LENGTH`` characters.
        """
        for _ in range(20):
            nickname = f"{choice(self.names)} from {choice(self.towns)}"
            if len(nickname) <= MAX_NICKNAME_LENGTH:
                return nickname
        return nickname[:MAX_NICKNAME_LENGTH].rstrip()
