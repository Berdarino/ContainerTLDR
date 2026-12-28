## v19.6.3 (2026-12-16)

### Maintenance

- Install upstream git-lfs in the Ubuntu runner and helper images [!8162](https://gitlab.com/gitlab-org/gitlab-runner/-/merge_requests/8162)
- Remove the Kubernetes deploy trigger from Runner pipelines [!8191](https://gitlab.com/gitlab-org/gitlab-runner/-/merge_requests/8191)

## v19.5.6 (2026-12-16)

### Maintenance

- Remove the Kubernetes deploy trigger from Runner pipelines [!8192](https://gitlab.com/gitlab-org/gitlab-runner/-/merge_requests/8192)
- Install upstream git-lfs in the Ubuntu runner and helper images [!8163](https://gitlab.com/gitlab-org/gitlab-runner/-/merge_requests/8163)

## v19.5.5 (2026-12-02)

### Security fixes

- Keep alternate cache archive paths inside the cache directory [!8080](https://gitlab.com/gitlab-org/gitlab-runner/-/merge_requests/8080)
- Limit the output of job input expressions to 8 MiB per job for 19.5 [!8007](https://gitlab.com/gitlab-org/gitlab-runner/-/merge_requests/8007)

### Bug fixes

- Default fastzip archiver concurrency to 1 for streamed output for 19.5 [!8057](https://gitlab.com/gitlab-org/gitlab-runner/-/merge_requests/8057)

### Maintenance

- Warn when a job uses the alpine3.21 helper image flavor [!8003](https://gitlab.com/gitlab-org/gitlab-runner/-/merge_requests/8003)
- Update golang.org/x/crypto to the openpgp carve-out commit for 19.5 [!7978](https://gitlab.com/gitlab-org/gitlab-runner/-/merge_requests/7978)
- Revert golang.org/x/crypto to 0.58.0 on 19.5 to keep DSA key support [!7948](https://gitlab.com/gitlab-org/gitlab-runner/-/merge_requests/7948)
- Skip the docs:check Hugo build job on release tags [!8068](https://gitlab.com/gitlab-org/gitlab-runner/-/merge_requests/8068)
- Update base images to 0.0.68 for 19.5 [!8061](https://gitlab.com/gitlab-org/gitlab-runner/-/merge_requests/8061)
- Update base images to 0.0.67 for 19.5 [!8046](https://gitlab.com/gitlab-org/gitlab-runner/-/merge_requests/8046)
- Update base images to 0.0.65 for 19.5 [!7989](https://gitlab.com/gitlab-org/gitlab-runner/-/merge_requests/7989)
- Update step-runner to v0.46.0 with expression output limits for 19.5 [!7995](https://gitlab.com/gitlab-org/gitlab-runner/-/merge_requests/7995)

## v19.5.4 (2026-11-24)

### Security fixes

- Apply allowed_users to Docker service containers [!7903](https://gitlab.com/gitlab-org/gitlab-runner/-/merge_requests/7903)

### Maintenance

- go: Update module github.com/saracen/fastzip to v0.2.1 [!7887](https://gitlab.com/gitlab-org/gitlab-runner/-/merge_requests/7887)
- Update RUNNER_IMAGES_VERSION to 0.0.62 for 19.5 [!7849](https://gitlab.com/gitlab-org/gitlab-runner/-/merge_requests/7849)
- Update Go modules and base images for 19.5 with security fixes [!7830](https://gitlab.com/gitlab-org/gitlab-runner/-/merge_requests/7830)
- Update Go, base images and Go modules for 19.5 with security fixes [!7909](https://gitlab.com/gitlab-org/gitlab-runner/-/merge_requests/7909)

