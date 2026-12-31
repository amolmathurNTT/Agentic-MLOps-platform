# AWS Emulator (local AWS)

Tested on 2026-12-30 with version 1.0.1509, Podman 6.1.4 (rootless, WSL) on Windows 11.
All commands run from the project root in PowerShell.

```powershell
# Once: start the Podman machine and build the image
podman machine start --update-connection=false agentic-mlops
podman --connection agentic-mlops build -t aws-emulator:1.0.1509 infra/aws-emulator

# Create and start the emulator
New-Item -ItemType Directory -Force .local-state\aws-emulator
podman --connection agentic-mlops run -d --name aws-emulator --userns=keep-id:uid=1000,gid=1000 `
  -p 127.0.0.1:9297:9297 `
  -v "${PWD}\.local-state\aws-emulator:/home/emulator/.aws/emulator" aws-emulator:1.0.1509

# Check it (takes under a minute)
python infra/aws-emulator/smoke_test.py

# Stop, start again
podman --connection agentic-mlops stop aws-emulator
podman --connection agentic-mlops start aws-emulator
```

- **Stopping or restarting deletes everything in it** and creates new credentials and a new certificate.
- There is no memory limit: rootless Podman on WSL rejected `--memory` on this machine.
- Credentials and the certificate are in `.local-state/aws-emulator/9297/`, which is not committed.
