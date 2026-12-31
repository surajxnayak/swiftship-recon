# Deploying the dashboard

The app is a single Streamlit file, `app.py`. On first start it builds its SQLite database from `data/seed/`, so a
deployment needs no database, no secrets and no setup step.

## Streamlit Community Cloud (free)

1. Push this repository to GitHub as a **public** repository.
2. Go to <https://share.streamlit.io>, sign in with GitHub and start a new app (the **Create app** button).
3. Fill in: repository, branch `main`, main file path `app.py`.
4. Open **Advanced settings** and choose **Python 3.12**. Community Cloud takes the Python version from this setting,
   not from a file in the repository.
5. Deploy. The first build takes a few minutes while the requirements install.
6. Open the app's URL in a private browser window to confirm it loads without a login, then paste the URL into
   `README.md` in place of `YOUR-LIVE-LINK` and push.

Things to know:

- A public repository gives a public app: anyone with the link can open it without signing in.
- Community Cloud puts an app to sleep after 12 hours without traffic. A visitor then sees "This app has gone to sleep"
  with a **Yes, get this app back up!** button; anyone can press it, no login needed, and the app restarts in a minute
  or two. Visiting the app keeps it awake, so open it shortly before anyone is due to look at it.
- The app's disk is temporary. After a restart the database is rebuilt from the seed, so anything done through the
  dashboard (decisions, quarantine fixes, simulated feeds, the audit log) starts again from empty. The "Reset demo data"
  button does the same on demand, except that it keeps the audit log.
- The test suite passes on Python 3.11, 3.12, 3.13 and 3.14 with the pinned versions in `requirements.txt`.

## Optional: turn on the LLM diagnosis

The dashboard works fully without this. To enable the "Write with LLM" button, add these under **App settings > Secrets**
(any OpenAI-compatible chat completions endpoint works):

```toml
LLM_API_KEY = "your key"
LLM_BASE_URL = "https://api.groq.com/openai/v1"
LLM_MODEL = "llama-3.3-70b-versatile"
```

Check the provider's current model list before relying on a model name; they change. The LLM only rewrites sentences.
Its answer is discarded unless every ID, date and dollar figure in it matches the database.

## Anywhere else

Any host that can run `streamlit run app.py --server.port $PORT --server.address 0.0.0.0` works (Render, Railway,
Hugging Face Spaces). Set `SWIFTSHIP_DB` to a writable path if the repository folder is read-only.
