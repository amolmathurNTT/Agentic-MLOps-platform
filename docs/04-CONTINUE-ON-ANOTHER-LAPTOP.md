# Continue on another laptop

How to carry on with this project in a new Claude Code session on a different computer.

## 1. Before you start

Install Git, [Podman](https://podman.io), Docker Compose, [uv](https://docs.astral.sh/uv/), Node.js, Claude Code, and Chrome or Edge. The project was built on Windows 11 with Podman 6.1.4, Docker Compose 5.7.1, uv 0.9.4 and Node.js 24. The laptop needs about 16 GB of memory.

The repository is private, so sign in to GitHub with an account that has access.

```powershell
git clone https://github.com/amolmathurNTT/Agentic-MLOps-platform.git
Set-Location Agentic-MLOps-platform
podman machine init agentic-mlops --cpus 4 --memory 4096 --disk-size 20
claude
```

## 2. The prompt

Paste this into Claude Code:

```text
Continue my agentic MLOps platform on this laptop. It was built on another one, and you have no
memory of that work. Everything you need is in this repository.

THE PROJECT
Agents turn a plain-language request, such as "predict which customers will churn", into a
checked, approved, deployed and monitored model. The idea comes from this video by Ayush Singh:
https://www.youtube.com/watch?v=01zrKLXiaFc

READ FIRST
- docs/01-HLD.md: the goal and the architecture
- docs/02-LLD.md: the design; section 18 has the build order, section 19 the open items
- docs/03-LOCAL-TESTING.md: how to set up, run and test
- infra/README.md: containers, and how to connect real Claude

DECISIONS I MADE
- Language model: Claude Opus on Amazon Bedrock, behind an adapter. For now use the fake one
  (provider: fake in configs/llm.yaml). I will add the AWS login or API key later.
- UI: React.
- Use the AWS Emulator as much as possible locally. Move to native AWS later.
- Later the agents go to Amazon Bedrock AgentCore Runtime, then Gateway, Memory, Identity and more.
- Each agent has its own folder in backend/agents/, with its code and a prompts/ folder.
- Prompts are Markdown files with a version. After changing one, raise its version and run
  backend.agents.prompts.
- Heavy work of the agents uses the Command pattern: the agent service saves a command, and the
  worker runs it in the sandbox.

WHERE IT STANDS
- Build steps 1 to 12 are done, with the fake model. The agent scenarios (evals/), the agent
  service container and the versioned prompts are done too.
- Step 13 is prepared but never run: the Bedrock adapter has not been tried with real Claude.
- On the old laptop the last full run passed: 115 unit and 250 integration tests. Nothing has been
  tested on this laptop yet.
- The agent service image has not been built for ARM64, which AgentCore Runtime needs.

HOW TO WORK WITH ME
- Use simple words. Explain a design before a large change.
- Test every step and show me the real results, including failures.
- Never run anything against real Claude, or anything else that costs money, without asking me.
- Never put keys or passwords in the chat or in files that go to git. Local passwords belong in .env.
- Commit and push only when I ask. Never force-push.
- Run at most three test files at the same time. More needs too much memory.

START WITH THIS
1. Read the documents above and check which tools are missing on this laptop.
2. Set up the project with docs/03-LOCAL-TESTING.md: "First time only", then steps 1 and 2. Ask me
   to set the two passwords in .env myself. The first start needs --build.
3. Run the unit tests, then tests/integration/test_agent_container.py, and show me the results.
4. Tell me briefly where the project stands and what you suggest next. Then wait for my decision.
```

## 3. What does not come along

| Missing on the new laptop | What to do |
|---|---|
| `.env` with the local passwords | Create it from `.env.example`. New passwords are fine |
| Runs, approvals, trained models and MLflow history | They stay on the old laptop. Start a new run to get a model |
| Demo customers | `demo.seed` and `demo.connect` load and connect them again |
| AWS login | Sign in again when real Claude is needed |
| The old Claude Code conversation | The prompt above replaces it |

**Working on both laptops:** push on the one you leave, and run `git pull` on the other before you start.
