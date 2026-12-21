# IAM roles and permissions

The wizard runs `gcloud` locally with **your** credentials. It can only do what your account is allowed to do.
This page lists the roles you need, and the roles the wizard grants to the identities it sets up for each microservice.

## 1. Roles you need to run the wizard

### The simple option

The **Owner** role (`roles/owner`) on the target project covers every stage.

The Editor role (`roles/editor`) is not enough, because it cannot change IAM policies.

### The least-privilege option

Ask a project administrator to grant you these predefined roles on the project.

| Role | Why the wizard needs it | Stage |
|---|---|---|
| Service Usage Admin (`roles/serviceusage.serviceUsageAdmin`) | Enable the APIs. | 2 `apis` |
| Service Account Admin (`roles/iam.serviceAccountAdmin`) | Create the service account that the microservice runs as. | 3 `identity` |
| Project IAM Admin (`roles/resourcemanager.projectIamAdmin`) | Grant a role to that service account, and to the Cloud Build account if it cannot build yet. | 4 `model_access`, 5 `build_access` |
| Cloud Run Source Developer (`roles/run.sourceDeveloper`) | Upload the generated microservice, build the container, and create the service. | 5 `build_access`, 6 `deploy` |
| Service Account User (`roles/iam.serviceAccountUser`) | Attach the service account to the service. | 6 `deploy` |
| Cloud Run Admin (`roles/run.admin`) | Set who can call the microservice: IAP, or everyone. | 6 `deploy`, 7 `iap` |
| IAP Policy Admin (`roles/iap.admin`) | Allow users through IAP. **Only if you choose IAP.** | 7 `iap` |
| Secret Manager Admin (`roles/secretmanager.admin`) | Store the Gemini API key. **Only if you choose an API key.** | 4 `api_key` |
| Agent Platform User (`roles/aiplatform.user`) | Call Gemini Neon locally via ADC (`gcloud auth application-default login`) after step 2 to consolidate your prompt and schema. | Step 2 → 3 (local) |

Stage 1 (`preflight`) and stage 8 (`verify`) only read the project and the service. The roles above include those permissions.

An administrator can grant the roles with these commands:

```bash
PROJECT_ID=your-project-id
MEMBER=user:you@example.com

for ROLE in \
    roles/aiplatform.user \
    roles/serviceusage.serviceUsageAdmin \
    roles/iam.serviceAccountAdmin \
    roles/resourcemanager.projectIamAdmin \
    roles/run.sourceDeveloper \
    roles/iam.serviceAccountUser \
    roles/run.admin \
    roles/iap.admin; do
  gcloud projects add-iam-policy-binding "$PROJECT_ID" \
      --member="$MEMBER" --role="$ROLE" --condition=None
done
```

Add `roles/secretmanager.admin` to the list if you plan to use an API key.

### If you cannot get a role

Every stage shows its exact commands before it runs.
You can ask an administrator to run the commands of one stage, then choose **Skip this stage** in the wizard (or `--skip STAGE` on the command line).
The `deploy` stage cannot be skipped.

## 2. Roles the wizard grants

For each microservice, the wizard creates one service account and grants the narrowest roles that make it work.
`SERVICE` is the service name you chose. `PROJECT_NUMBER` is the number of your project.

| Identity | Role | Granted on | When |
|---|---|---|---|
| `SERVICE-run@PROJECT_ID.iam.gserviceaccount.com`, the identity of the microservice | Agent Platform User (`roles/aiplatform.user`) | The project | Gemini authentication is ADC |
| The same service account | Secret Manager Secret Accessor (`roles/secretmanager.secretAccessor`) | The secret `SERVICE-gemini-api-key` only | Gemini authentication is an API key |
| The default Cloud Build service account of the project | Cloud Run Builder (`roles/run.builder`) | The project | Only if that account cannot build yet |
| The IAP service agent, `service-PROJECT_NUMBER@gcp-sa-iap.iam.gserviceaccount.com` | Cloud Run Invoker (`roles/run.invoker`) | The service only | Access is IAP |
| Each user, group or domain you listed | IAP-secured Web App User (`roles/iap.httpsResourceAccessor`) | The service only | Access is IAP |

Notes:

- The service account name is the service name, cut to 26 characters, followed by `-run`.
- Stage 5 first reads which account Cloud Build uses. It grants nothing when that account already holds
  `roles/run.builder`, `roles/cloudbuild.builds.builder`, `roles/editor` or `roles/owner`.
- With open access, the wizard grants no role. It deploys with `--no-invoker-iam-check`, which lets anyone call this one service.
- The wizard never grants a role to your own account.

## 3. Organization policies that can block a stage

| Policy | Effect | What to do |
|---|---|---|
| `constraints/run.managed.requireInvokerIam` | Open access is refused. Stage 6 fails, or stage 8 reports that the service refuses public requests. | Choose IAP in the wizard. |
| `constraints/iam.allowedPolicyMemberDomains` | IAP members from other domains are refused in stage 7. | List members of an allowed domain. |
| `constraints/iam.disableServiceAccountCreation` | Stage 3 fails. | Ask an administrator to create the service account named in the plan. Stage 3 then finds it and changes nothing. |

IAP has one more requirement. For a project that is not part of a Google Cloud organization, or for users outside your organization, you must first configure OAuth for IAP in the console.
See [Configure IAP for Cloud Run](https://cloud.google.com/run/docs/securing/identity-aware-proxy-cloud-run).

## 4. Access to the Gemini models

Each microservice calls the model selected in step 3 (`gemini-4-carbon`, `gemini-4-neon`, `gemini-helium`, or `gemini-decision-2` for classification via the Decisions API). Your project must be allowed to use it.
Gemini Carbon is limited to verified enterprise customers.
Gemini Helium is available on the `global` and `us` locations (`eu` is not supported).
Gemini Decision 2 (`gemini-decision-2`, Preview) uses the Decisions API with ADC (`roles/aiplatform.user`) and is not available on projects enforcing ITAR or IL5 compliance constraints.

When the project lacks access, the microservice answers `502` and its Cloud Run logs show the reason, for example `403 PERMISSION_DENIED` or `404 NOT_FOUND`.
Select another model or location in step 3/4 and deploy again.

## 5. Remove what was created

The wizard never deletes anything. It prints these commands at the end of a deployment.

```bash
gcloud run services delete SERVICE --region=REGION --project=PROJECT_ID

# ADC: remove the role, then the service account.
gcloud projects remove-iam-policy-binding PROJECT_ID \
    --member=serviceAccount:SERVICE-run@PROJECT_ID.iam.gserviceaccount.com \
    --role=roles/aiplatform.user --condition=None

# API key: remove the secret instead.
gcloud secrets delete SERVICE-gemini-api-key --project=PROJECT_ID

gcloud iam service-accounts delete SERVICE-run@PROJECT_ID.iam.gserviceaccount.com --project=PROJECT_ID
```

Deleting the service also removes the IAP and Cloud Run Invoker grants, because they are attached to the service.
The container images stay in the Artifact Registry repository `cloud-run-source-deploy`. Delete them there if you no longer need them.

## 6. Cloud Storage permissions

By default, the wizard never grants project-wide Cloud Storage access so each microservice stays least-privilege. If you call the microservice with a Cloud Storage URI (`gcs_uri`) or a Cloud Storage folder (`gcs_folder` offline batch), grant bucket-scoped access to the microservice's service account (`SERVICE-run@PROJECT_ID.iam.gserviceaccount.com`):

| Mode | Required role on the bucket | Why |
|---|---|---|
| Online single file (`gcs_uri`) | Storage Object Viewer (`roles/storage.objectViewer`) | Lets Gemini / the service read the document object. |
| Offline batch folder (`gcs_folder`) | Storage Object User (`roles/storage.objectUser`) | Lets the microservice list documents in `gcs_folder`, upload the generated JSONL manifest (`input.jsonl`), and read `predictions*.jsonl` when `?include_results=true` is requested. |

Grant bucket-scoped access with:

```bash
BUCKET=your-bucket-name
SA=SERVICE-run@PROJECT_ID.iam.gserviceaccount.com

# For offline batch (gcs_folder) and single-file gcs_uri:
gcloud storage buckets add-iam-policy-binding "gs://$BUCKET" \
    --member="serviceAccount:$SA" \
    --role="roles/storage.objectUser"
```

If you specify a separate output bucket via `output_gcs_uri`, grant `roles/storage.objectUser` on that output bucket as well. For cross-project buckets or buckets with restricted IAM, ensure the [AI Platform Service Agent](https://cloud.google.com/iam/docs/service-agents#ai-platform-service-agent) (`service-PROJECT_NUMBER@gcp-sa-aiplatform.iam.gserviceaccount.com`) can read input objects and write batch outputs to the destination bucket. Offline batch mode also requires **Application Default Credentials (`adc`)** (not Express Mode API keys) and Gemini Helium, Neon, or Carbon (not `gemini-decision-2`).

For **Decisions API (`gemini-decision-2`)** classification microservices using `gcs_uri`, the calling service account requires `storage.objects.get` (included in `roles/storage.objectViewer`), and when using the `us` or `eu` endpoint, `gs://` URIs must reference buckets within that multi-region's location boundary.
