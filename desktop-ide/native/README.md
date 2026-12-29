# Native gateway IDE

Open `/ide/` on the gateway. The browser uses that origin for BEAST requests. Electron retains its configured gateway. Mission Journey is available from the navigation. The Trust page reads the GEN21 host capture and compares its boot identity to the host boot. The capture timestamp and measured candidate identify what the host recorded. This observation grants no execution authority.

## Run on Valinor

The native image uses OPUS commit `c669e50a83cd351ef28d67003755ac7c04fde05a` and its installed image ID `sha256:717342f5e343e6e5fe1d8db913fd6f136804904d7e9274d8e3f04d76c002a092`. The build checks the image ID and both patched source files. It carries forward the IDE from `13a6860e8fc14d8c950f9f152b7175b688a69e2f`. The source branch also installs the renderer and read models in the repository gateway. Native crystal operations require the OPUS runtime.

From the repository root, with Docker, Node, Python, curl, OpenSSL and socat installed, run

```sh
desktop-ide/native/build.sh
desktop-ide/native/run.sh
```

The build retrieves the Monaco archive specified in the npm lock file. Set `BEAST_MONACO_TARBALL` to use a local copy. The image also installs the locked npm and ESLint toolset and digest-pinned Linux x86-64 Ruff wheel. The launcher starts a disposable, network-isolated native gateway. A loopback socket relay serves the browser at port 8196 by default. Set `BEAST_IDE_PORT` to choose another port. The launcher prints the reader token file and the exact stop command. Enter the token in the page's evidence form. The launch account's PATH and PYTHONPATH determine which installed workstation tools are discovered.

To enable the native BRACHIUM projection set `BEAST_PROJECTION_ARCHIVE` to the qualified R12G archive directory before launching. Optional workloads report missing inputs and credentials through the native gateway. Supply `BEAST_GEN21_RECORD_DIR` when the host stores its Gate 3 state outside the default directory. The launcher reads the host record through a read-only mount. BPF/XDP experiment readings carry their receipt identities separately from gateway-visible measurements. Each launch has its own disposable stores and evidence reader. Stop the instance after review to release these stores.

Installed local LLMs are discovered through the workstation's loopback Ollama service on port 11434. The gateway uses a private Unix socket scoped to this launch for model discovery and local inference. Model installation, deletion, and cloud inference are outside this bridge. Use **Models → Refresh**, or the model picker in **Editor Cortex**.

The workstation launcher supplies public Commons trust roots and three fixed loopback endpoints (8111–8113). The native verifier checks lattice attestations and fresh endpoint challenges every two minutes. The bridge accepts discovery challenges and scoped reads. The IDE lists signed inventory counts and permits browsing public bucket metadata. Job Choir and Space Forge use the workstation public verifiers. Their appraisal and signing authorities remain with their operators.

Models shows the launch account’s NVIDIA listing when available alongside public catalog metadata. The workstation loads its NVIDIA listing credential locally. The gateway receives only the returned IDs and listing status. Use `python3 desktop-ide/native/provider-catalog.py` to refresh the bundled reference and public provider lists.

Editor Cortex lists supported text models from the workstation NVIDIA listing. Starting the launcher with `BEAST_IDE_NVIDIA_HOSTED=1` enables explicit hosted requests through a launch-private socket. The host reads the NVIDIA key for the fixed chat endpoint. Select a listed model and use **Verify NVIDIA model** to send a short, potentially billable test. A successful response unlocks that model for the current editor session. Auto discovery and refresh issue no model completions.
