# flagloop portal frontend

Run `make portal` from the repository root and open `http://localhost:8000/login/demo-alice`
for the student view or `http://localhost:8000/login/demo-teacher` for the tutor dashboard.

After editing React components, run:

```sh
npm --prefix frontend ci
npm --prefix frontend run build
```

Commit the rebuilt `flagloop/portal/static/portal.js` with source changes. The existing
Lambda packaging includes the bundle, so the portal can start and deploy without Node.
The stylesheet lives in `flagloop/portal/static/portal.css`.

FastAPI renders the initial page data and processes form submissions. Jinja supplies
the HTML fallback and safely serializes the data used by the React screens.

The tutor dashboard groups challenges by lifecycle state. Finished includes retired
challenges and challenges whose optional `deadline_at` (UTC Unix seconds on the
DynamoDB challenge item) has passed. This deadline classifies dashboard rows.
