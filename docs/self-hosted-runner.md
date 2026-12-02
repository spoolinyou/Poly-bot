# Run the buttons on your own PC (free)

GitHub doesn't charge for jobs that run on your own computer (a "self-hosted runner"). This sets up
your Windows PC to run every PolyCracker button and test, inside a small Linux environment (WSL)
that can't see your Windows files. About 20 minutes, once. (DECISIONS D60)

**What you need:** Windows 10 (version 2004 or later) or Windows 11, about 15 GB free, and the PC
left on and awake while buttons run.

## 1. Install Ubuntu (WSL)

1. Right-click **Start** → **Terminal (Admin)** (or "Windows PowerShell (Admin)").
2. Run:
   ```
   wsl --install -d Ubuntu-24.04
   ```
3. Restart the PC if it asks. Ubuntu opens by itself afterwards: pick a username and password
   (this is only for Ubuntu; remember the password).

## 2. Keep Ubuntu running in the background

Windows stops Ubuntu when no window is open. In **Terminal (Admin)** run these two lines:
```
Set-Content "$env:USERPROFILE\.wslconfig" "[wsl2]`nvmIdleTimeout=-1"
schtasks /create /tn "PolyCracker runner" /sc onlogon /rl highest /tr "wsl.exe -d Ubuntu-24.04 --exec sleep infinity" /f
```
Then: **Settings → System → Power → Screen and sleep → "When plugged in, put my device to sleep
after" → Never.**

## 3. Install the tools

Open **Ubuntu** from the Start menu and run:
```
curl -fsSLo setup.sh https://raw.githubusercontent.com/spoolinyou/Poly-bot/claude/ticklock-project-setup-58oowt/infra/runner/setup-wsl-runner.sh
bash setup.sh
```
The repository is private, so that link needs you signed in. If it fails, open the file on GitHub
(`infra/runner/setup-wsl-runner.sh`), press **Raw**, copy everything, and in Ubuntu run `nano setup.sh`,
paste, press Ctrl+O, Enter, Ctrl+X, then `bash setup.sh`.

It asks for your Ubuntu password once. When it says **Done**, close Ubuntu. In **Terminal (Admin)**
run `wsl --shutdown`, then open Ubuntu again.

## 4. Connect it to GitHub

1. On GitHub open **spoolinyou/Poly-bot → Settings → Actions → Runners → New self-hosted runner**.
2. Pick **Linux** and **x64**.
3. Copy the commands under **Download** and **Configure** into Ubuntu, one by one. When the
   configure step asks questions, press **Enter** to accept each default.
4. Make it start by itself, in the same folder (`actions-runner`):
   ```
   sudo ./svc.sh install
   sudo ./svc.sh start
   ```
5. Back on the GitHub Runners page the runner shows as **Idle** (green). 

## 5. Switch the buttons to your PC

**GitHub → Settings → Secrets and variables → Actions → Variables tab → New repository variable**
- Name: `RUNNER`
- Value: `self-hosted`

Every button and test now runs on your PC. Tell Claude, and it will check that a job runs there.

## Switching back

Delete the `RUNNER` variable: everything runs on GitHub's machines again (using the monthly
allowance). Your PC can stay set up for next time.

## Good to know

- One job at a time: a push that runs several test jobs takes a few minutes longer than on GitHub.
- If the PC is off or asleep, button presses wait in GitHub's queue (up to 24 h) and run when it's back.
- The runner only serves this private repository. Jobs can't reach your Windows files (the setup
  turns that off) or the trading server's keys; deploys reach the server the same way GitHub's
  machines do, through AWS.
- To remove it: GitHub Runners page → the runner → Remove, then in Ubuntu
  `cd actions-runner && sudo ./svc.sh stop && sudo ./svc.sh uninstall`.
