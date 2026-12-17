# Story and voice setup

1. Copy .env.example to .env in this project folder.
2. Add your own Groq or Gemini key to .env. Do not put keys in Python files or share them in chat. Provider usage can have limits or charges, so check the provider account before generating.
3. Run python magic_factory.py from this folder. Press Enter at the mode prompt for CEO mode, or run python magic_factory.py --mode 0.
4. CEO mode checks recent YouTube results and ranks them by view velocity, then asks the writer to create an original concept. The script is reviewed before rendering, revised once if needed, and rejected if it still fails review.
5. Reddit Studio defaults to story mode and a consistent EdgeTTS narrator. EdgeTTS is listed in requirements.txt.

## Optional Instagram trends

Instagram trend research runs only when INSTAGRAM_ACCESS_TOKEN and INSTAGRAM_USER_ID are set in .env. Meta requires an Instagram Business or Creator account plus app-review approval for Instagram Public Content Access and instagram_basic. The official hashtag endpoint allows up to 30 unique hashtags per account in a rolling seven-day period. See [Meta's Hashtag Search requirements](https://developers.facebook.com/documentation/instagram-platform/instagram-api-with-facebook-login/hashtag-search).

## Old credentials

The prior source had provider credentials embedded in code. Those values have been removed; revoke the old keys with their providers and use fresh keys in your private .env.
