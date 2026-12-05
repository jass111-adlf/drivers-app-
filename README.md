# Fleet Dispatch

Fleet Dispatch gives dispatchers a desktop workspace and drivers a mobile PWA. Dispatchers schedule routes, manage accounts and vans, inspect evidence, and reopen submitted routes with a reason. Drivers use the same sign-in page and land in a workspace scoped to their own assignments.

## Assignment and evidence rules

- An assignment ties a driver and van to a date. Routes with the same driver and van share their start and end inspections. Drops are identified by serial number.
- A drop requires at least two verified photos and accepts up to five. Each vehicle inspection requires five. All required evidence and registered uploads for the route must be verified before submission.
- Use **Update route** to change the drop count, driver, or van on that route. Removing drops deletes the highest numbered stops from the route and keeps their uploaded photos under **Removed drops**. Delivery proofs follow the route. Vehicle photos stay associated with the van inspected. A submitted route reopens if the change leaves required proof outstanding.
- Deactivation removes sign-in access and future assignment eligibility. Existing records keep their account and van references while those records are retained.
- The day status checks every assigned route and rechecks the backing objects. A photo captured while disconnected appears on the driver's device immediately. It becomes visible to administrators as an upload attempt once the device registers it with the backend.
- Administrators see **Unattempted** before any upload is registered, **Attempted** for pending, failed, or incomplete proof, and **Submitted** once the required proof is verified.
- **Download day** saves a ZIP for the selected date across all assignments. Each route has numbered drop folders and vehicle inspection folders. Removed drop proofs and earlier inspections have their own folders. If a verified photo cannot be read, the ZIP lists it in `download-issues.txt`.

## Retention

An assignment expires 48 elapsed hours after midnight at the end of its assignment date in the configured operations time zone. Its routes, drops, upload records, photos, and audit entries are hidden at the deadline. A retention worker removes the objects, verifies deletion, and then deletes the relational records. It keeps the evidence references for a retry if storage deletion fails. Audit activity is visible until the same 48-hour deadline, including when evidence cleanup needs a retry. Account and van audit entries use their own event date. Account and van master records remain available.

The end-of-day clock can retain parts of three operating days at once. At the specified average of 2.7 GB per day, allow approximately 8.1 GB at the daily peak, plus margin for variations and cleanup retries.

An unconfirmed photo stays queued on the device if its assignment expires before it can sync. It is shown as blocked with the reason. The retention worker controls backend records and storage objects.

## Run the local demo

Python 3.12 and a modern browser are sufficient. Use a virtual environment and disposable sample credentials.

```sh
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
export FLEET_DEMO=1
export FLEET_SECRET_KEY="$(python -c 'import secrets; print(secrets.token_urlsafe(64))')"
python manage.py migrate
```

Set `FLEET_DEMO_ADMIN_PASSWORD` and `FLEET_DEMO_DRIVER_PASSWORD` to separate temporary passwords of at least 12 characters. Then seed an empty demo database and start the server.

```sh
python manage.py seed_fleet_demo
gunicorn fleet.wsgi:application --bind 127.0.0.1:3000 --workers 1 --no-control-socket
```

For the built-in Django development server on macOS, Linux, or Windows, use the following command in place of Gunicorn.

```sh
python manage.py runserver 127.0.0.1:3000 --noreload --nothreading
```

### Windows PowerShell

Run these commands from the project directory. Choose two disposable demo passwords of at least 12 characters when prompted.

```powershell
py -3.12 -m venv .venv
$python = ".\.venv\Scripts\python.exe"
& $python -m pip install -r requirements.txt
$env:FLEET_DEMO = "1"
$env:FLEET_SECRET_KEY = (& $python -c "import secrets; print(secrets.token_urlsafe(64))")
$env:FLEET_DEMO_ADMIN_PASSWORD = (& $python -c "import getpass; print(getpass.getpass('Administrator demo password '))")
$env:FLEET_DEMO_DRIVER_PASSWORD = (& $python -c "import getpass; print(getpass.getpass('Driver demo password '))")
& $python manage.py migrate
& $python manage.py seed_fleet_demo
& $python manage.py runserver 127.0.0.1:3000 --noreload --nothreading
```

### Open the demo

Open [http://localhost:3000/](http://localhost:3000/). The seed command is for the first run. On later starts, run the server with `FLEET_DEMO=1` and reuse the same local database in `.runtime/`.

Use `dispatcher` for the admin workspace or `driver` for the sample North Loop route. The default local time zone is `Asia/Kolkata`. Demo photos are marked sample evidence. Localhost qualifies as a secure browser context. A phone connecting over the network needs an HTTPS origin.

On an iPhone, open the driver workspace in Safari and use **Share → Add to Home Screen**. On Android Chrome use **Install app** or **Add to Home screen**. Sign in on the app before using it offline. On supported browsers Fleet Dispatch asks for persistent storage, checks the storage estimate, and saves the source image to IndexedDB before upload preparation. Keep the app open when possible. Reopening it with a connection resumes the saved queue. A browser or operating system can suspend the PWA or reclaim storage, and uploads cannot continue reliably after a force close.

## Production configuration

For the production procedure, including AWS, DNS, secrets and other container hosts, see [Deploy Fleet Dispatch](DEPLOYMENT.md).

Use PostgreSQL, a private general-purpose AWS S3 bucket, and an HTTPS reverse proxy. The demo stores its objects on the local filesystem for review. Database rows record the evidence and its verification state. Photo bytes live separately in the private evidence store and are streamed only through the administrator endpoint.

| Setting | Value |
| --- | --- |
| `FLEET_SECRET_KEY` | A long random secret from the deployment secret store |
| `FLEET_ALLOWED_HOSTS` | Comma-separated application hostnames |
| `FLEET_TIME_ZONE` | The IANA time zone used to define the business day |
| `DATABASE_URL` | PostgreSQL connection URI with percent-encoded credentials |
| `FLEET_DATABASE_SSLMODE` | TLS mode, default `require`. Use `verify-full` with a trusted CA where supported |
| `FLEET_EVIDENCE_BUCKET` | Dedicated private AWS S3 bucket that has never had versioning enabled |
| `FLEET_RUNTIME_DIR` | Writable directory for collected static files and runtime metadata |
| `FLEET_TRUST_PROXY` | Set to `1` behind a proxy that overwrites `X-Forwarded-Proto` |
| `FLEET_TRUSTED_ORIGINS` | Allowed HTTPS origins, when the proxy and request host require them |
| `AWS_DEFAULT_REGION` | Region containing the evidence bucket |

Leave `FLEET_DEMO` unset. Use a least-privilege workload role with `s3:GetObject`, `s3:PutObject`, and `s3:DeleteObject` on the bucket’s `evidence/*` keys and `s3:ListBucket`, `s3:GetBucketVersioning`, and `s3:GetBucketPublicAccessBlock` on the dedicated bucket. Enable all four bucket-level S3 Block Public Access settings and bucket owner enforced object ownership. The storage adapter checks these public access settings and versioning on first use. The app requests SSE-S3 and a SHA-256 checksum when it writes. Verification reads the persisted object checksum and byte count. Configure database backups, exports and bucket replication with the agreed retention window before using real evidence.

Run these once per release. Bootstrap is needed for the first administrator only.

```sh
python manage.py migrate
python manage.py collectstatic --noinput
python manage.py create_fleet_admin dispatcher --name "Dispatch supervisor"
```

Run the web process and a supervised retention process respectively. Restrict network access to the web listener so requests pass through the HTTPS proxy.

```sh
gunicorn fleet.wsgi:application --bind 0.0.0.0:3000 --workers 2 --threads 4 --timeout 75 --no-control-socket
python manage.py expire_operations --apply --watch
```

A single `python manage.py expire_operations` call reports eligibility without deleting records. Monitor storage errors and retention worker failures. The application excludes expired records from reads as soon as the deadline passes even if deletion needs a retry.

## Verification

```sh
FLEET_DEMO=1 python manage.py check
FLEET_DEMO=1 python manage.py test operations
```

The workflow tests cover role and assignment isolation, CSRF checks, checksum mismatch, idempotent retry, route submission, storage existence, vehicle reassignment, and retention retry. Provide `DATABASE_URL` for a disposable PostgreSQL instance to run the same tests there. Django creates and destroys a test database. The tests use isolated local photo storage.
