# Optional local AI double-check

A small AI model on this Mac reads each note again. When it disagrees with the first reading, you are asked which is right.

GI Log works with its rule matcher alone. Comparisons use one local GGUF. The app starts and stops its own authenticated llama.cpp server on loopback. All inference runs offline.

## Installed Mac app

Follow the [Mac installation guide](INSTALL.md). The installer verifies the [official b13132 runtime](https://github.com/ggml-org/llama.cpp/releases/tag/b13132) for the chip. Intel uses CPU only. Apple silicon uses the runtime’s automatic placement. From v0.11.1 the installer retrieves the [pinned 4-bit file](../src/giwrvu/desktop/model.json) from [Hugging Face](https://huggingface.co/asadkass/gi-wrvu-readers). It needs no account or token. Only the model file downloads. The app never sends notes to Hugging Face.

An upgrade from v0.11.0 keeps your existing reader choice. If you have no reader yet, choose **More → Settings → Medicare files and AI reader → AI double-check → Download AI double-check · 2.55 GiB**. A partial download changes the button to **Continue download · 2.55 GiB**. A verified copy enables **Download again · 2.55 GiB** in Settings. The working copy stays in place until the replacement passes its checks.

For manual setup, open **More → Settings → Medicare files and AI reader → AI double-check → Use a file from this Mac → Open models folder**. Put `giwrvu-qwen35-4b-v21-q4_k_m.gguf` directly there. Choose **Check copied file**. Wait for a matching SHA-256, then select **Test AI double-check**. It averages five synthetic examples, then sets a limit of three times the slowest plus two seconds, rounded up and bounded to 5–300 seconds. Repeat on a new Mac. Clearing the folder and choosing **Save folder** disables the reader, including after restart.

## Apple silicon source checkout

These commands are for developers who want a separate checkout. The installed app supplies its own runtime.

1. Install the [Homebrew llama.cpp package](https://formulae.brew.sh/formula/llama.cpp) and the tracker environment. Run these commands from the repository root with Homebrew and uv installed.

   ```sh
   brew install llama.cpp
   llama-server --version
   uv sync --locked --python 3.12
   mkdir -p "$HOME/giwrvu-models"
   chmod 700 "$HOME/giwrvu-models"
   ```

2. Use a local transfer to copy only `giwrvu-qwen35-4b-v21-q4_k_m.gguf` into that folder. Keep both the folder and the case database outside cloud sync. The file is 2,741,241,728 bytes. Check the SHA-256 before use.

   ```sh
   cd "$HOME/giwrvu-models"
   echo 'd8a2adeacbdca578cc319114db23a0256caad0f1c7ddd44e6607760da0b5a8ca  giwrvu-qwen35-4b-v21-q4_k_m.gguf' | shasum -a 256 -c -
   pwd
   cd -
   ```

3. After the check reports OK, copy the absolute folder path printed by `pwd`. Start the app from the repository root with the commands below. If launching through a service later, make sure that service can find `llama-server` on its PATH.

## Linux

Use a llama.cpp build that includes Qwen3.5 support. The [Qwen3.5 implementation](https://github.com/ggml-org/llama.cpp/blob/v1.2.0/src/models/qwen35.cpp) and [GGUF converter](https://github.com/ggml-org/llama.cpp/blob/v1.2.0/conversion/qwen.py) are in the official source. The tested Linux binaries were build b13132, commit `756aea708`. On the development machine the CUDA runtime for these binaries lives beside the llama.cpp build.

```sh
export PATH="$HOME/llama.cpp/llama-b13132:$PATH"
export LD_LIBRARY_PATH="$HOME/llama.cpp/cudart-llama-b13132-bin-ubuntu-cuda-12.8-x64:${LD_LIBRARY_PATH:-}"
llama-server --version
echo 'd8a2adeacbdca578cc319114db23a0256caad0f1c7ddd44e6607760da0b5a8ca  private/models/m6c/giwrvu-qwen35-4b-v21-q4_k_m.gguf' | sha256sum -c -
realpath private/models/m6c
```

Use the absolute path printed by `realpath`. The two environment settings above are specific to this WSL installation.

## Enable or turn off comparisons

```sh
uv run --locked giwrvu serve
```

Open [Settings](http://127.0.0.1:8000/settings?section=medicare#reader) in the local app. Under **Local models folder**, paste the absolute folder path and save. Refresh after a few seconds and compare the displayed SHA-256 with the value above. The hash identifies the file. A saved hash alone does not establish that the server is installed or that inference succeeded.

Save a synthetic draft with a procedure type to check the setup. Review appears immediately. The first comparison includes model load time. The app quietly continues with the matcher if the file or server is absent, a request times out, or a reply fails validation. If you need to diagnose an installation, first check `llama-server --version`, the file name, local permissions and the hash. The app never needs a key from a remote model provider.

Clear the folder and save to turn off comparisons. This keeps past readings and decisions intact. The folder setting belongs to the selected local database. Use a separate database for a demo. See the [M6c record](notes/M6c.md) for measured results and the CPU conversion command.
