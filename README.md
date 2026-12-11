# 🦈 Shark Music Bot

A well‑architected Discord music bot built with [discord.py](https://discordpy.readthedocs.io/), `yt-dlp`, and `FFmpeg`. Engineered with a modular Cog‑based design and a decoupled service layer, delivering high‑quality audio streaming through fully integrated Slash Commands.

> [!NOTE]
> Updated to use Discord's new [DAVE protocol](https://discord.com/blog/bringing-dave-to-all-discord-platforms)

## 🎚️ Features
- **Multi-Source Playback:** Play audio from YouTube (via URL or search queries; downloaded first, up to 20 minutes per track) and stream from SoundCloud.
- **Direct Audio Uploads:** Play music directly from file uploads and Discord CDN links (configurable formats up to 10MB).
- **Slash-Command Interface:** Uses Discord's integrated Slash Commands for intuitive interactions and a cleaner server experience.
- **Rich Embeds:** Dynamic "Now Playing" and queued track updates, featuring video thumbnails and personalized accent colors based on the invoking user's color.
- **Player Controls:** Each "Now Playing" card has pause, skip and an **Effects** button. Effects opens a panel only you can see, to switch bass boost, reverb, speed and pitch on the track that is playing; the card shows everyone which effects are on. Effects apply to YouTube tracks and stay on for the following tracks until reset.
- **Live Progress:** The card shows a progress bar for YouTube tracks and uploads of known length, updated every 10 seconds.
- **Custom Icons:** Button icons and the progress bar are drawn by `scripts/build_icons.py` into `utils/icons/` and uploaded as application emoji when the bot starts; a redrawn icon replaces its old version on the next restart. If Discord refuses them, standard emoji are used.
- **Smart Resource Management:**
  - Automatically disconnects from voice channels after a configurable period with nothing playing.
  - Automatically leaves when left alone in a voice channel to conserve resources.

## ⌨️ Commands
- `/play [search] [file]`: Queue and play a track. Provide a search query/URL for YouTube/SoundCloud, or directly attach a supported audio file.
- `/skip`: Skips the currently playing song and advances to the next track in the queue. Stops playback if no more tracks are in the queue.
- `/leave`: Disconnects the bot from the current voice channel and clears the active queue.
- `/clean [limit]`: Purges bot-authored messages from the current channel (default limit: 100, maximum 500). Requires Manage Messages.
- `/name`: Changes your nickname in the server to a randomly generated one for fun.

The card's buttons can be used by anyone in the bot's voice channel. In the effects panel, bass steps through its levels and back to off, speed and pitch each have a down and an up button either side of the current value (press the value to return it to normal), and **Reset all** clears every effect.

## 📦 Installation
1. Clone the repository:
   ```bash
   git clone https://github.com/0zean/shark-bot.git
   cd shark-bot
   ```
2. Install dependencies (Python 3.12+; `ffmpeg` and `ffprobe` must be in your PATH):
   ```bash
   uv sync
   ```
3. Create a Discord application, add a **Bot** to it, invite it with the `bot` and `applications.commands` scopes, and copy the token. No privileged intents are needed.
4. Create a `.env` file:
   ```env
   DISCORD_TOKEN=your_bot_token_here
   ```
5. Run the bot:
   ```bash
   uv run python shark.py
   ```

## 🤝 Contributing
Contributions are welcome! Feel free to open issues or submit pull requests. Please follow the existing code style.

## 📄 License
This project is licensed under the GNU GPLv3 License – see the `LICENSE` file for details.
