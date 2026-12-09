# Azure LLM Speech (MAI-Transcribe) Setup

Azure LLM Speech is a **remote, cloud-only** transcription engine. Its enhanced
mode is backed by Microsoft's **MAI-Transcribe** models
(`mai-transcribe-2.5`, the only one the app offers; the older
`mai-transcribe-2`, `mai-transcribe-1.5` and `mai-transcribe-1` are removed and a
saved choice moves to it) from the Microsoft AI (MAI) team, served through Microsoft
Foundry / the Azure Speech service. "Azure LLM Speech" is the name of the
service and MAI-Transcribe the name of the model behind it: they are one
engine in this app, not two, and Microsoft offers no MAI API outside Azure.

> **Not verified against the live service.** No Azure resource was available
> when this integration was written or when MAI-Transcribe-2 (2026-09-19) and
> MAI-Transcribe-2.5 (2026-12-09) were added. The request follows Microsoft's
> documented contract exactly; the first thing to do after entering an
> endpoint and key is **Test** in the Azure row of the Providers tab.

There is **no local / ONNX runtime** for these models, and Microsoft does not
publish their parameter count. Earlier Microsoft pages called the feature
**public preview** (no SLA); the pages about MAI-Transcribe-2.5 (read
2026-12-09) say neither "preview" nor "generally available", so check before
relying on an SLA.

In this app, Azure runs in **batch mode only** (the synchronous
"fast transcription" `:transcribe` API). It is not wired into streaming mode.

## Why you need both an endpoint and a key

Every other remote provider in this app needs only an API key. Azure is the
exception: the request URL is **per-resource**, so you must supply **two**
things:

1. **Endpoint** — your resource URL, e.g.
   `https://<resource-name>.cognitiveservices.azure.com`
2. **Key** — the resource access key

Both come from the same place in the Azure portal (see below).

## Prerequisites

- An Azure subscription ([free account](https://azure.microsoft.com/free/)).
- An **Azure AI Speech / Foundry** resource in a **region that supports LLM
  Speech with MAI-Transcribe**. Microsoft's MAI-Transcribe page (read
  2026-12-09, updated 2026-12-03) lists the same nine regions for MAI-Transcribe-2
  and MAI-Transcribe-2.5: `centralindia`, `centralus`, `eastus`, `northeurope`,
  `southeastasia`, `swedencentral`, `westeurope`, `westus`, `westus2` (three in
  Europe: Ireland, Sweden, the Netherlands). If enhanced mode returns `Enhanced mode
  is currently not supported yet`, the resource is in another region — create
  one in a listed region instead. Current list:
  <https://learn.microsoft.com/azure/ai-services/speech-service/regions?tabs=llmspeech>

## Step-by-step setup

1. **Create the resource**
   - In the [Azure portal](https://portal.azure.com), create a
     *Azure AI Services* / *Speech* resource in a region that supports LLM
     Speech.

2. **Copy the endpoint and key**
   - Open the resource → **Keys and Endpoint**.
   - Copy the **Endpoint** (looks like
     `https://<resource>.cognitiveservices.azure.com`).
   - Copy **KEY 1** (or KEY 2).

3. **Configure the app**
   - Open **Settings → Providers → Cloud providers**.
   - Paste the key into the **Azure** field.
   - Paste the endpoint into the **Endpoint** field (directly below the
     Azure row).
   - Click **Save API Keys** (the endpoint is saved together with the keys).

4. **Verify**
   - Click **Test** in the Azure row. The app posts a ~1-second silent clip
     to validate the endpoint, key, and region. A green result (the line under
     the groups, and a check mark in the row) means you are ready.

5. **Use it**
   - On the Transcription tab, set **Engine** to *Remote (Azure LLM Speech)*.
   - Pick a **Remote Model** (`mai-transcribe-2.5` is the only one offered and
     covers the most languages; another id can be typed).
   - Dictate as usual — Azure transcribes after you stop (batch).

> The app accepts a full endpoint URL, a bare host
> (`<resource>.cognitiveservices.azure.com`), or just the resource name; it
> normalizes all three to the correct `:transcribe` URL.

## Models

| Model | Notes |
|-------|-------|
| `mai-transcribe-2.5` (default) | Announced 2026-12-03. 65 languages: the 60 of MAI-Transcribe-2 plus Welsh, Croatian, Javanese, Burmese and Serbian. Keyword biasing up to 10,000 words (the app does not send it, below) |

Removed from the app (a saved choice moves to `mai-transcribe-2.5`, once, with the "Speech model updated" notice): `mai-transcribe-2` (announced 2026-09-03, 60 languages, 200 keywords; still supported by Microsoft, removed on 2026-12-09 because the app offers only a vendor's newest model), `mai-transcribe-1.5` (announced 2026-06-02, 43 languages, $0.36/hour; removed 2026-11-24) and `mai-transcribe-1` (**deprecated by Microsoft on 2026-08-20**; removed 2026-11-24). Only a hand-typed id the app does not know stays as typed.

The app stores the lower-case id and sends the spelling Microsoft documents
(`MAI-Transcribe-2.5`) with the transcript style `clean`. The service also
offers speaker diarization, word timestamps and a phrase list for keyword
biasing (`phraseList.phrases`: up to 10,000 words for 2.5, 200 keywords for 2);
this app sends none of those, so **Custom vocabulary has no effect on Azure**
and no vocabulary limit applies.

A settings file from before MAI-Transcribe-2 that has no Azure endpoint in it
once moved to the then-new default (settings schema 24): without an endpoint
the engine could never run, so the stored model was never a choice. Every
retired model, with or without an endpoint, now moves to the current one.

## Languages

Multilingual by default (`Auto`). Selecting a specific language sends a `locales`
hint to the service. German and English are both supported, as are 63 more
(65 in all for MAI-Transcribe-2.5, Microsoft's table of 2026-12-09). The app maps its
`no` (Norwegian), `tl` (Tagalog / Filipino) and `jw` (Javanese) codes to Azure's
`nb`, `fil` and `jv` automatically.

## Cost and free tier

- **There is no Free (F0) tier for this feature.** Microsoft's
  [quotas and limits page](https://learn.microsoft.com/en-us/azure/ai-services/speech-service/speech-services-quotas-and-limits)
  (checked 2026-09-21, `ms.date` 2026-09-09) lists "Not applicable" in the
  Free (F0) column for every row under "LLM speech quotas and limits" and
  "Fast transcription" — the two features this app's Azure engine uses. A
  resource must be **Standard (S0)** before any request from this app can
  succeed at all. This page previously stated a "5 audio hours/month" F0
  allowance for this engine; that figure was wrong (it likely described a
  different, older Speech feature) and has been removed.
- A general new-account [Azure free account](https://azure.microsoft.com/free/)
  credit (currently $200, valid 30 days) can pay for early testing on an S0
  resource, but it is a whole-account credit shared with every other Azure
  service, not something specific to Speech.
- **Pay-as-you-go (Standard, S0):** Microsoft's announcement of MAI-Transcribe-2.5
  (microsoft.ai, 2026-12-03) says the models are "all at $0.10 per hour of
  audio", with no limited-time wording and no later price. For MAI-Transcribe-2
  the same company announced "$0.10 per hour as a limited-time offer until the end
  of the year" (2026), and the Azure Speech pricing page (read 2026-12-09) shows
  no figures (every price is "$-") and has no 2.5 row; its MAI-Transcribe-2 row
  carries "Limited-time promotional offer till 12/31/2026". Whether 2.5's $0.10
  ends on that date is therefore **unknown**; Microsoft has published no price
  for 2027.
- Always confirm current pricing on the
  [Azure Speech pricing page](https://azure.microsoft.com/pricing/details/speech/).

## Limits and notes

- **Batch only** in this app (no streaming/live partials).
- **Preview status unclear** — earlier pages said public preview (no SLA); the
  2.5 pages say neither preview nor generally available. Behavior and pricing can change.
- Audio: WAV, MP3 or FLAC according to the MAI-Transcribe page. **Two
  Microsoft pages disagree on the size/duration limit, both current as of
  2026-09-21**: the
  [REST reference for the `transcribe` endpoint](https://learn.microsoft.com/rest/api/speechtotext/transcriptions/transcribe)
  documents the `audio` parameter as "shorter than 2 hours in audio duration
  and smaller than 250 MB in size", while the
  [quotas and limits page](https://learn.microsoft.com/en-us/azure/ai-services/speech-service/speech-services-quotas-and-limits)
  and the
  [LLM Speech how-to page](https://learn.microsoft.com/en-us/azure/ai-services/speech-service/llm-speech)
  give the larger pair: the how-to page says "less than five hours long and
  less than 500 MB in size", the quotas page lists "< 500 MB" and "< 5 hours
  per file". This app
  cannot resolve the discrepancy without a live Azure resource to test
  against; plan for the smaller, older figure (250 MB / 2 hours) until it is
  verified which one the service actually enforces. The app holds every
  request to one hour and 250 MB and sends a longer recording in
  consecutive parts cut at quiet points, so the discrepancy decides only
  how many requests a very long import takes (2026-09-27).
- Data leaves your machine and is processed in Azure. For fully offline use,
  pick a local engine instead.

## Troubleshooting

| Symptom | Likely cause / fix |
|---------|--------------------|
| `Authentication failed (HTTP 401/403)` | Key is wrong, or the key does not match the configured endpoint/region. Re-copy both from **Keys and Endpoint**. |
| `Endpoint not found (HTTP 404)` | Endpoint URL is wrong, or the resource is in a region without LLM Speech. |
| `Bad request (HTTP 400) … Enhanced mode … not supported` | The region does not support LLM Speech yet. Create the resource in a supported region. |
| `SSL certificate verification failed` | Corporate proxy (e.g. Zscaler). See [SSL / proxy issues](advanced-setup.md#ssl--proxy-issues). |

## References

- LLM Speech API: <https://learn.microsoft.com/azure/ai-services/speech-service/llm-speech>
- MAI-Transcribe model: <https://learn.microsoft.com/azure/ai-services/speech-service/mai-transcribe>
- REST reference (limits): <https://learn.microsoft.com/rest/api/speechtotext/transcriptions/transcribe>
- Quotas and limits (F0/S0, checked 2026-09-21): <https://learn.microsoft.com/en-us/azure/ai-services/speech-service/speech-services-quotas-and-limits>
- MAI-Transcribe-2.5 announcement (price, 65 languages, read 2026-12-09): <https://microsoft.ai/news/mai-transcribe-2-5>
- MAI-Transcribe-2 announcement (price): <https://microsoft.ai/news/mai-transcribe-2-is-the-fastest-most-accurate-and-cheapest-speech-recognition-model-in-the-world/>
- Azure Speech pricing: <https://azure.microsoft.com/pricing/details/speech/>
- Azure free account (general credit): <https://azure.microsoft.com/free/>
- Cost comparison across providers: [provider-costs.md](provider-costs.md)
