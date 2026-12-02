# Fundraiser Lottery Draw (Streamlit)

Upload Zoom screenshots → names are read automatically → choose lottery players →
seeded, verifiable draw of amounts → assign helpers → download Excel.

## Run on your computer
```bash
pip install -r requirements.txt
copy .env.example .env      # Mac/Linux: cp .env.example .env
# open .env and paste your ANTHROPIC_API_KEY (and an APP_PASSWORD if you like)
streamlit run app.py
```

## Put it online for one event (Streamlit Cloud + your Squarespace domain)
1. Create a free GitHub account → New repository (Private) → upload every file in this folder
   (keep the `paste_zone` folder).
2. Go to share.streamlit.io → sign in with GitHub → **Create app** → pick the repo, `app.py`.
3. Advanced settings → **Secrets**, paste:
   ```toml
   APP_PASSWORD = "choose-a-password"
   ANTHROPIC_API_KEY = "sk-ant-..."
   ```
   (Online, Streamlit Secrets replace the .env file. Never upload .env to GitHub — .gitignore blocks it.)
4. Deploy. You get a link like `https://mk-fundraiser.streamlit.app`.
5. Squarespace: Domains → alvtat.com → Domain Forwarding → Add rule →
   Forward from `draw` → Forward to the streamlit.app link → Save.
   `draw.alvtat.com` now opens the app (the address bar shows the streamlit.app link).
6. After the event: Export tab → Download Excel → delete the app on share.streamlit.io,
   delete the GitHub repo, and remove the Squarespace forwarding rule.

Note: the free host can restart if the app sits idle; download the Excel file as soon as the draw ends.

## Data
Everything is saved to `data/state.json`, so a page refresh doesn't lose the draw.
Use the sidebar to reset.

## Adding screenshots
Take a screenshot (Win+Shift+S), press Ctrl+V anywhere on the page, then click **Read**.
Keep the `paste_zone` folder next to app.py.

## Tips
- The Participants panel (popped out and enlarged) reads best. Scroll and paste several screenshots; duplicates are skipped.
