# Alphabet Poster Quickstart

## Setup

Activate the workspace virtual environment:

```bash
source .venv/bin/activate
```

Install the Python dependencies:

```bash
pip install -r requirements.txt
```

## Run the Streamlit App

Start the app from the project root:

```bash
streamlit run alphabet_poster_app.py
```

Then open the local URL Streamlit prints, usually:

```text
http://localhost:8501
```

## Run with Docker

Build the image from the project root:

```bash
docker build -t alphabet-poster:latest -f /mnt/user/projects/alphabet_poster/Dockerfile /mnt/user/projects/alphabet_poster
```

Run the container:

```bash
docker run -d --name alphabet-poster --restart unless-stopped --network br0 --ip 192.168.50.53 \
  -e ALPHABET_POSTER_OUTPUT_DIR=/rick_photos \
  -e ALPHABET_POSTER_REFERENCE_DIR=/rick_reference_samples \
  -e POSTGRES_DSN='postgresql://USER:PASSWORD@POSTGRES_HOST:5432/litellm_db' \
  -v /mnt/user/data/media/Photos/Rick:/rick_photos \
  -v /mnt/user/projects/alphabet_poster/reference_samples:/rick_reference_samples \
  alphabet-poster:latest
```

Open:

```text
https://alphabetposter.mybestfriendmatt.com
```

Generated posters save to:

```text
/mnt/user/data/media/Photos/Rick
```

Reference samples save to:

```text
/mnt/user/projects/alphabet_poster/reference_samples
```

The app is also listed in Homepage under **AI & Automation** as
**Alphabet Poster Studio**.

## Run Without Activating the Virtual Environment

You can also use the workspace virtual environment directly:

```bash
.venv/bin/pip install -r requirements.txt
.venv/bin/streamlit run alphabet_poster_app.py
```

## Backend Notes

The app can generate images through either:

- A LiteLLM/OpenAI-compatible image API, defaulting to `http://localhost:4000`
- A ComfyUI API, defaulting to `http://192.168.50.3:8188`

Make sure whichever backend you choose is running before generating posters.

## Reference Uploads, Ratings, and Learning Data

Rick can add more style references from the sidebar:

```text
Add Reference Image -> upload an image -> add a short description -> Save Reference Image
```

After posters generate, each output appears with a 1-5 star rating control. Ratings
are saved to Postgres when `POSTGRES_DSN` is configured. The app creates these
tables automatically:

```text
alphabet_poster.reference_samples
alphabet_poster.poster_generations
alphabet_poster.generation_runs
alphabet_poster.generation_variants
alphabet_poster.generation_feedback
alphabet_poster.workflow_settings
alphabet_poster.model_recommendations
```

Once at least five posters have ratings, the app can use Rick's ratings to guide
future prompts. This is a lightweight preference-learning loop: it stores which
prompts, styles, and images Rick liked or disliked, then adds preference guidance
to later generations. It does not fine-tune the FLUX model yet; full training can
be added later after enough rated examples exist.

For a stronger feedback loop, enable **Generate Variants** in the sidebar. The app
will generate multiple versions per letter, save the full ComfyUI workflow JSON
and runtime settings for each variant, and let Rick mark the best one with tags
such as `readable_letter`, `good_caption_text`, or `too_busy`. Those ratings and
tags feed the recommender that chooses future prompt hints and preferred
style/workflow defaults.

## ComfyUI Setup

This workspace is configured to use the ComfyUI instance on the Unraid server:

```text
http://192.168.50.3:8188
```

Before generating posters, test that this machine can reach ComfyUI:

```bash
curl http://192.168.50.3:8188/system_stats
```

In the Streamlit app, choose:

```text
Backend: ComfyUI
ComfyUI API Base: http://192.168.50.3:8188
```

## Use the Bundled ComfyUI Workflows

The app includes a workflow preset selector. The default preset is:

```text
FLUX 2 Klein 4B FP8 (recommended)
```

It uses these files from the ComfyUI model folders:

```text
models/diffusion_models/flux-2-klein-base-4b-fp8.safetensors
models/text_encoders/qwen_3_4b.safetensors
models/vae/flux2-vae.safetensors
```

Additional bundled presets are available for:

```text
FLUX 2 Klein 4B FP8 (recommended)
FLUX 2 Dev FP8 (native safetensors)
FLUX 2 Dev Q4 GGUF
FLUX 2 Turbo (experimental)
FLUX 1 / legacy custom
SD 1.5 fallback
```

The new FLUX 2 workflow files are:

```text
comfyui_workflows/alphabet_poster_flux2_klein_api.json
comfyui_workflows/alphabet_poster_flux2_turbo_api.json
comfyui_workflows/alphabet_poster_flux2_dev_fp8_api.json
comfyui_workflows/alphabet_poster_flux2_gguf_api.json
```

If your ComfyUI server uses different filenames, edit the matching `unet_name`,
`clip_name`, or `vae_name` values in the app's workflow box before generating.

The workflow includes the required `{{PROMPT}}` placeholder. The app replaces it
for each selected letter-word pair, submits the workflow to ComfyUI, waits for the
first output image, and saves it locally.

## Create a Custom ComfyUI Workflow

In ComfyUI:

1. Load or create a working FLUX text-to-image workflow.
2. Confirm it generates one image successfully inside ComfyUI.
3. In the positive prompt text box, put this placeholder wherever the alphabet prompt should go:

```text
{{PROMPT}}
```

For example:

```text
{{PROMPT}}
```

or:

```text
{{PROMPT}}, crisp details, clean typography
```

4. Export the workflow in API format.
5. Paste the full exported JSON into the app's "ComfyUI Workflow JSON" box.

The app replaces `{{PROMPT}}` for each letter, submits the workflow to ComfyUI, waits for the output image, and saves the result locally.

Do not use the regular ComfyUI workflow JSON if it fails in the app. The app needs the API-format JSON, which is the node-id-based format used by ComfyUI's `/prompt` endpoint.
