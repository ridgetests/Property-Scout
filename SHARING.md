# Sharing Scout between two people

Likes, hides, comments and added places live in a private Firebase Realtime Database (free Spark plan). Until `docs/sync-config.js` is filled in, sharing is off and Scout keeps everything on the one phone.

## Setting it up (about 10 minutes, easier on a computer)
1. Go to https://console.firebase.google.com and create a project. You don't need Google Analytics.
2. **Authentication** > Get started > Email/Password > Enable. Then under **Users**, add one login for each person. Each gets a long User UID.
3. **Databases & Storage > Realtime Database** > Create database > Belgium (europe-west1) > Locked mode.
4. In its **Rules** tab, replace everything with the contents of `firebase-rules.json`, then Publish.
5. In its **Data** tab, add `scout`, inside it `members`, and inside that each User UID with that person's first name as the value.
6. Put the project's **Web API key** (Project settings) and the **database address** (top of the Data tab) into `docs/sync-config.js`.

The API key and address are public by design. The rules are what keep the list private: only the UIDs under `members` can read anything, and nobody can like, comment or delete as somebody else. Never put a password in this repo.
