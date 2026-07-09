# Deploy — Cloud Run Service + Cloud Workflows + Eventarc

The pipeline deploys as **one Cloud Run Service** (the HTTP entrypoints in
`lit_agent_studio.api.app`) driven by **Cloud Workflows**, triggered by
**Eventarc** when a file lands in GCS. Every step is idempotent + checkpointed, so
a retry resumes on a fresh container — no work lost.

> These are the commands to run at deploy time; nothing here runs automatically.
> Project `nyayanidhi-zero`, region `asia-south1`. Auth is the service account's
> ADC — no key files.

## 0. Names

```bash
PROJECT=nyayanidhi-zero
REGION=asia-south1
SA=lit-agent-studio-run@$PROJECT.iam.gserviceaccount.com
BUCKET=nyayanidhi-zero-lit-agent-studio
SQL=nyayanidhi-zero:asia-south1:lit-agent-studio-db
IMAGE=$REGION-docker.pkg.dev/$PROJECT/las/api:latest
```

## 1. Service account + IAM

```bash
gcloud iam service-accounts create lit-agent-studio-run --project=$PROJECT

for ROLE in roles/cloudsql.client roles/cloudsql.instanceUser \
            roles/documentai.apiUser roles/aiplatform.user \
            roles/storage.objectAdmin; do
  gcloud projects add-iam-policy-binding $PROJECT \
    --member="serviceAccount:$SA" --role="$ROLE" --condition=None
done

# IAM DB user for the SA. NOTE: drop the ".gserviceaccount.com" suffix for the
# username (Cloud SQL convention for service-account IAM users).
gcloud sql users create lit-agent-studio-run@$PROJECT.iam \
  --instance=lit-agent-studio-db --type=cloud_iam_service_account --project=$PROJECT
# Then grant it schema rights once (psql/connector as the postgres admin):
#   GRANT ALL ON SCHEMA public TO "lit-agent-studio-run@nyayanidhi-zero.iam";
```

## 2. Build + push the image

```bash
gcloud artifacts repositories create las --repository-format=docker \
  --location=$REGION --project=$PROJECT      # once
gcloud builds submit --tag $IMAGE --project=$PROJECT
```

## 3. Deploy the Cloud Run Service

```bash
gcloud run deploy lit-agent-studio \
  --image=$IMAGE --region=$REGION --project=$PROJECT \
  --service-account=$SA \
  --add-cloudsql-instances=$SQL \
  --no-allow-unauthenticated \
  --min-instances=0 --timeout=3600 --concurrency=4 --cpu=2 --memory=4Gi \
  --set-env-vars=GCP_PROJECT_ID=$PROJECT,\
CLOUD_SQL_INSTANCE_CONNECTION_NAME=$SQL,\
CLOUD_SQL_DATABASE=lit_agent_studio,\
CLOUD_SQL_IAM_USER=lit-agent-studio-run@$PROJECT.iam,\
DOCAI_LOCATION=us,DOCAI_OCR_PROCESSOR_ID=2f9084f45002d9f6,\
VERTEX_LOCATION=us-central1,\
GEMINI_BOUNDARY_MODEL=gemini-2.5-pro,GEMINI_ENRICH_MODEL=gemini-2.5-flash,\
GCS_BUCKET=$BUCKET,GCS_PREFIX=cases,\
OCR_WORKERS=8,ANNEX_DETECT_WORKERS=8,ANNEX_ENRICH_CONCURRENCY=12

SERVICE_URL=$(gcloud run services describe lit-agent-studio \
  --region=$REGION --project=$PROJECT --format='value(status.url)')
```

`--timeout=3600` is the 60-min request cap; long files survive it via resume
(the Workflow retries → a fresh container continues from the checkpoint).
`--concurrency=4` keeps a few heavy OCR/LLM runs from starving one instance.
`--memory=4Gi` covers a ~10K-page single file (raw bytes + text held during
assembly). Only an *enormous* single file (>10K pages) would need more, or the
streaming refactor; per-file fan-out means many files don't add to one run's RAM.

## 4. Deploy the Workflow

```bash
gcloud workflows deploy las-pipeline \
  --source=deploy/workflow.yaml --location=$REGION --project=$PROJECT \
  --service-account=$SA \
  --set-env-vars=SERVICE_URL=$SERVICE_URL

# the workflow SA must be able to invoke the (private) service
gcloud run services add-iam-policy-binding lit-agent-studio \
  --region=$REGION --member="serviceAccount:$SA" --role=roles/run.invoker
```

## 5. Eventarc: GCS upload → Workflow

```bash
gcloud projects add-iam-policy-binding $PROJECT \
  --member="serviceAccount:$SA" --role=roles/workflows.invoker
gcloud projects add-iam-policy-binding $PROJECT \
  --member="serviceAccount:$SA" --role=roles/eventarc.eventReceiver

gcloud eventarc triggers create las-on-upload \
  --location=$REGION --project=$PROJECT \
  --destination-workflow=las-pipeline --destination-workflow-location=$REGION \
  --event-filters="type=google.cloud.storage.object.v1.finalized" \
  --event-filters="bucket=$BUCKET" \
  --service-account=$SA
```

Now: a file uploaded to `gs://$BUCKET/cases/<case>/raw/<file>/<name>` fires the
trigger → workflow registers it → normalize → annexurize, with per-file fan-out
across containers and full resume on any retry.

## Upload contract (frontend / clients)

To get a file processed, write it to the canonical key (e.g. via a signed URL):

```
cases/<case_id>/raw/<file_id>/<filename>
```

Create the case first (`POST /cases` → `case_id`) and mint a `file_id` (uuid4)
client-side. The Eventarc trigger handles the rest. (For local/manual runs, the
`las add-file` CLI does the upload + registration for you.)

## Storage lifecycle (reclaim derived bytes)

Page images and per-page OCR sidecars are *derived* (re-creatable) and live under
`<prefix>/cache/`. A GCS Object Lifecycle rule auto-deletes them so they don't
accumulate (the raw PDF + canonical `normalized_text.txt` are permanent and NOT
under `cache/`). Apply once:

```bash
gcloud storage buckets update gs://$BUCKET --lifecycle-file=deploy/gcs-lifecycle.json
# verify
gcloud storage buckets describe gs://$BUCKET --format="json(lifecycle_config)"
```

Rules (`deploy/gcs-lifecycle.json`): delete `cache/ocr/` after **7 days**,
`cache/pages/` after **30 days**. If you change `GCS_PREFIX` from `cases`, update
the `matchesPrefix` values in that file to match.

## Read API (UI) — later

The same image also serves reads; deploy a second scale-to-zero Cloud Run Service
(or reuse this one) for the future UI/TS layer to query cases, segments, and
artifacts from Postgres.
