# Bingo 80 Telegram Mini App (virtual-points demo)

This project is a continuous Bingo 80 demo:
- 60-second betting window per round
- live 1–80 board and countdown
- 20 numbers revealed every 2 seconds
- late joiners see the current round state
- free spectators; virtual-points bets only
- no deposits, withdrawals, or real-money payments

## Important
Never commit `.env`, bot tokens, or private credentials. Configure `BOT_TOKEN` and `WEBAPP_URL` as hosting environment variables.

## Run locally
1. Create a virtual environment and install `requirements.txt`.
2. Set `BOT_TOKEN` and `WEBAPP_URL` in a local `.env`.
3. Run `uvicorn bot:app --host 0.0.0.0 --port 8000`.
4. Open the Mini App using the Telegram bot's `/start` button. Telegram Web Apps require HTTPS for public deployment.

## Deployment
The included `render.yaml` describes an always-on paid Render web service with a persistent disk. A free sleeping service is not suitable for a continuously running game. Set `BOT_TOKEN` and `WEBAPP_URL` in the service environment. Set `WEBAPP_URL` to the deployed HTTPS service URL.

## Existing local database
The app uses `bingo80.db` and adds missing round columns automatically. Stop the old bot before starting this app. To migrate an existing database to hosting, export and securely import it; do not upload credentials.
