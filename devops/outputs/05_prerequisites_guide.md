# Prerequisites Guide – dSahilP/crew-repo  

## Required GitHub Secrets  

| Secret Name | Classification | Purpose | Example Format | Required |
|-------------|----------------|---------|----------------|----------|
| *None detected* | – | – | – | No |

*The repository’s current workflow (`.github/workflows/python-app.yml`) does not reference any `${{ secrets.* }}` values, so no GitHub Secrets are required at this time.*  

---

## Runtime Requirements  

- **Python 3.9** – required by `actions/setup-python@v5` in the **test** and **build** jobs.  

> **Note:** The workflow also uses `actions/setup-python@v2` (deprecated) in the **build** job. It should be upgraded to `@v5` to stay consistent and receive the latest security updates.  

---

## Cloud Provider Setup  

*No cloud‑provider‑specific actions (AWS, GCP, Azure, etc.) are used in the current workflow.*  

---

## Docker & Registry Configuration  

*The workflow does not build or push Docker images, so no Docker registry credentials or IAM permissions are needed.*  

---

## External Services  

*No external services (databases, message queues, third‑party APIs, etc.) are accessed from the workflow.*  

---

## Repository Settings  

- **Environments:** The workflow does not declare any `environment:` fields, so no GitHub Environments need to be created.  
- **Branch protection rules:** Not required for the workflow to run, but you may want to protect `main` as per your organization’s policy.  
- **CODEOWNERS:** No `.github/CODEOWNERS` file is referenced; adding one is optional for review governance.  

---

## Quick Start Checklist  

1. [ ] **Verify runtime** – Ensure the runner can install Python 3.9 (default `ubuntu-latest` supports this).  
2. [ ] **Update deprecated actions** –  
   - Change `actions/checkout@v2` → `actions/checkout@v4` (already done in the **test** job).  
   - Change `actions/setup-python@v2` → `actions/setup-python@v5` in the **build** job.  
3. [ ] **Fix deprecated commands** – Replace the `set-output` and `set-env` usages with the modern `$GITHUB_OUTPUT` and `$GITHUB_ENV` syntax (as described in the remediation notes).  
4. [ ] **Add missing test dependencies** – Insert a step before the “Run tests” step to install the project’s dependencies (e.g., `pip install -r requirements.txt` or at least `pip install pytest`).  
5. [ ] **Correct the malformed upload step** – Replace the placeholder `uses:` block with a valid action, e.g.:  

   ```yaml
   - name: Upload build artifact
     uses: actions/upload-artifact@v4
     with:
       name: dist-package
       path: dist/
   ```  

6. [ ] **Commit the workflow fixes** and push to `main`.  
7. [ ] **Re‑run the workflow** via the GitHub UI or with the CLI:  

   ```bash
   gh workflow run python-app.yml
   ```  

Once the above items are completed, the CI pipeline should execute without the previously observed failures.