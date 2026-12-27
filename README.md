# Model Archive Downloader

**[Download the latest published Windows app (x64)](https://github.com/skidneydudz/model-archive-downloader/releases/latest/download/Model-Archive-Downloader.exe)** · [Release notes and checksum](https://github.com/skidneydudz/model-archive-downloader/releases/latest)

Choose from 102 built-in models or load your own Hugging Face repositories. Tick the drives you want to use, preview the space needed, then download and verify your selection. You can pause and resume the queue. [Browse the model catalogue](CATALOG.md)

## New in 1.3.0

Click **DudZ & Kestrel** in the catalogue to find the 23 public releases from [jamescaden](https://huggingface.co/jamescaden). You can also search for `jamescaden`. The entire set takes 366.912 GB and includes multiple formats for some models. Tick individual rows or use **Select shown**, then review the **Selected** tab before downloading.

The catalogue also adds Qwen3.8 27B NariQ 3.0bpw GGUF and Qwen-Image 2.1 Uncensored Omni BF16. [See the files, sizes and workflow notes](CATALOG.md).

### Load your own Hugging Face models

1. Open **My models** and click **Load my models**. You can use your existing Hugging Face CLI login or enter a read token under **Hugging Face access…**. The token needs permission to read the repositories you want to see.
2. The app lists models you own, including private repositories your token can read. Each entry uses the full repository at the revision found when you load the list. A matching built-in entry shares its checkbox across both tabs. Click **Refresh** to check for new revisions.
3. Choose the models to archive. The **Selected** tab combines choices from both tabs, including any hidden by a filter. Check the private count and choose a trusted destination. Anyone who can read the archive folder can see downloaded files and their local manifests.

The account list stays in memory for this session. Use **Hugging Face access… → Clear session models** to remove account-only entries and clear the entered token. Existing downloads and your saved CLI login stay in place. To resume an account-only download after restarting, reload the same account and select the same revision and archive folder. Reloading the account list requires internet access.

## Qwen4 models

Under **Qwen4**, choose [Qwen4 35B A3B](https://huggingface.co/Qwen/Qwen4-35B-A3B) and the [OpenUncensored community version](https://huggingface.co/OpenUncensored/Qwen4-35B-A3B-Uncensored). Each entry downloads a full checkpoint of about 113.68 GB. Allow 227.36 GB plus filesystem overhead for both. Existing archives can use the new executable with the same destination folder.

## Get started

**Portable Windows app.** Open the downloaded `Model-Archive-Downloader.exe`. It includes Python, the interface and the model catalogue. When it sits beside an existing `Model Archive` folder, the app fills in that destination automatically.

**Run from source.** Extract the source ZIP or clone this repository. Install Python 3.11 or newer with Tk support. On Windows, double-click **Start Model Archive.cmd**. On macOS or Linux, open the source folder in a terminal and run `python3 gui.py`. On Debian or Ubuntu, the system Python uses the `python3-tk` package. [Python downloads](https://www.python.org/downloads/)

1. In **Storage**, tick the drives to use. Each uses a folder called `Model Archive` at the drive root on Windows. For an existing archive or another location, choose **Add folder…** or **Type path**. Click **Refresh** after connecting a drive.
2. Search by model or publisher, sort by size, then tick individual models or use **Select shown**. The **Selected** tab includes choices hidden by a search.
3. Click **Check space**. The **Transfers** tab shows each model’s planned drive. The sidebar shows free space and the amount assigned to each drive. A fresh copy of all 102 built-in models needs 15.437 TB plus filesystem overhead.
4. Choose **Parallel downloads** (1–8, default 2) and click **Download selected**. The queue starts with smaller models. Follow the speed, bytes left and verification progress on the **Transfers** tab. **Pause** and **Resume** hold and continue the current job.
5. Before unplugging a drive, click **Stop** and wait for the job to stop. To continue later, select the same folders and models and click **Download selected**. **Verify files** checks completed models across the selected folders offline.

### How the app shares storage

The planner assigns large models first, balancing the fraction of available space used on each selected volume. Each fresh model needs room on one drive. The planner counts folders on the same volume once, reserves 64 MiB on each drive and checks capacity again before downloading. When space runs out in the preview, add a drive or reduce the selection. A transfer only starts when the planned models fit.

Existing files stay in place. Partial downloads resume on the volume that holds them. If several models use an identical source, the downloader stores it once. An existing or shared component may therefore appear on a different drive from the rest of a model. Select all those drives for offline verification.

The downloader uses Python's standard library. You can run the command-line interface on a system without Tk. Downloading and verifying weights work on a computer without a GPU.

## When a model asks for a login

Public downloads can start anonymously. If a publisher requires approval, open the model link in the access prompt, sign in to Hugging Face, and accept or request access on that page. After approval, give the downloader a **read** token from the same account using its masked token field, then retry the model. For fine-grained tokens, allow reading the gated repositories you can access. [Hugging Face sign-in](https://huggingface.co/login) · [Create a token](https://huggingface.co/settings/tokens) · [Publisher access guide](https://huggingface.co/docs/hub/models-gated)

The **Hugging Face access…** button is always available. Use **Retry after approval** to retry blocked models while the other downloads finish. The masked token lasts for the app session. Each person uses their own account. If you already use the Hugging Face CLI, the downloader can read the active token saved by `hf auth login`. It also accepts `HF_TOKEN` from the process environment. [Official Hugging Face CLI guide](https://huggingface.co/docs/huggingface_hub/guides/cli)

## Command line

Run these commands from the source folder. On macOS and Linux, use `python3` where the examples use `py -3`. The destination is a folder of your choice. Model names are printed by the first command.

```powershell
py -3 downloader.py list
py -3 downloader.py list --account
py -3 downloader.py plan --all --destination "D:\Model Archive" --destination "F:\Model Archive"
py -3 downloader.py download --model "RealVisXL V5.0 FP16" --destination "D:\Model Archive"
py -3 downloader.py verify --model "RealVisXL V5.0 FP16" --destination "D:\Model Archive"
```

Repeat **--destination** to include more archive folders in a plan, download or verification. Repeat `--model` to select several entries. Use `download --all` or `verify --all` with your destination to process the built-in catalogue. The optional `list --account` command prints your account's model names, including private ones. Use the desktop app to download account-only entries. Downloads start with the smallest models, two at a time. Change concurrency with `--jobs 1` through `--jobs 8`. Use `--json-events` for machine-readable progress.

## What gets archived

Each source in [catalog.json](catalog.json) points to an immutable commit. Some entries preserve a whole repository. Others select a particular quantisation, checkpoint, projector, text encoder or VAE. The catalogue lists the exact selection. Saved model files retain their upstream names, alongside a local integrity manifest.

If you already have an archive made by an earlier version, choose its top-level archive folder and run **Check space**. The app recognises matching completed snapshots in that folder and its immediate archive groups, including the older selected-files layout. Loose model files from other applications need a fresh archive copy to participate in verification.

The downloader checks size and content against Hub metadata. It uses SHA-256 for large-file objects and Git blob hashes for ordinary Git files. The catalogue also pins a SHA-256 fingerprint of each file inventory. Verification reads the saved files from disk. If a publisher removes a revision or a file, an existing verified copy can still be checked offline.

Qwen3.8 27B also has a separately linked Ollama Q4_K_M package. To fetch that optional format using Ollama, run `ollama pull qwen3.8:27b-q4_K_M`. It includes the model and its vision projector. [Ollama package](https://ollama.com/library/qwen3.8:27b-q4_K_M)

Model licences, access terms and redistribution permissions are set by each publisher. Model cards are linked in the catalogue.

## Development

Run the offline tests from the repository root.

```sh
python -m unittest discover -v
```

To build the portable executable on Windows, install PyInstaller in the build environment and run `py -3 build_windows.py`. The result is `dist/Model Archive Downloader.exe`. [PyInstaller build documentation](https://pyinstaller.org/en/stable/usage.html)
