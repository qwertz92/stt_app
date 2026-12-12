import { closeSync, fstatSync, openSync, readSync } from "node:fs";
import { createInterface } from "node:readline";
import { pathToFileURL } from "node:url";

let AutoProcessor;
let GraniteSpeechForConditionalGeneration;
let pipeline;

async function loadRuntimeDependencies() {
  const transformers = await import("@huggingface/transformers");
  AutoProcessor = transformers.AutoProcessor;
  GraniteSpeechForConditionalGeneration =
    transformers.GraniteSpeechForConditionalGeneration;
  pipeline = transformers.pipeline;
  transformers.env.allowLocalModels = true;
  transformers.env.allowRemoteModels = false;
  transformers.env.useBrowserCache = false;
  transformers.env.useFSCache = true;
}

const TARGET_SAMPLE_RATE = 16000;
const FAILED_RUNTIME_RELEASE_MS = 500;
const GRANITE_MAX_CHUNK_SECONDS = 30;
const GRANITE_BOUNDARY_CONTEXT_SECONDS = 5;
const GRANITE_MIN_ENERGY_WINDOW_SAMPLES = 1600;
// Match the Python import decoder's minimum source rate (telephony).
const MIN_WAV_SAMPLE_RATE = 8000;
const MAX_WAV_DATA_BYTES = 512 * 1024 * 1024;
const MAX_WAV_CONTAINER_OVERHEAD_BYTES = 16 * 1024 * 1024;
const WAVE_FORMAT_PCM = 1;
const WAVE_FORMAT_IEEE_FLOAT = 3;
const WAVE_FORMAT_EXTENSIBLE = 0xfffe;
// A WAVEFORMATEXTENSIBLE fmt chunk is the 16-byte WAVEFORMATEX, a 2-byte
// cbSize, and a 22-byte extension (wValidBitsPerSample, dwChannelMask, the
// 16-byte SubFormat GUID).
const EXTENSIBLE_FMT_BYTES = 40;
const EXTENSIBLE_EXTENSION_BYTES = 22;
const MAX_WAV_FRAMES = TARGET_SAMPLE_RATE * 60 * 60 * 8;
const MAX_PROTOCOL_LINE_CHARS = 1024 * 1024;

// The model that loads through the high-level Transformers.js
// GraniteSpeechForConditionalGeneration pipeline (IBM's q4 package).
const GRANITE_PIPELINE_MODELS = new Set(["granite-speech-5.0-2b"]);

function parseArgs(argv) {
  const args = {
    server: false,
    model: "",
    modelPath: "",
    device: "auto",
    dtype: "q4",
    // The device a benchmark measured as fastest for this model. Optional: an
    // older Python caller sends no --prefer and the default keeps the normal
    // auto order.
    prefer: "",
    startAt: 0,
    reportAttempt: false,
  };
  for (let index = 0; index < argv.length; index += 1) {
    const value = argv[index];
    if (value === "--server") {
      args.server = true;
      continue;
    }
    if (value === "--model") {
      args.model = argv[index + 1] || "";
      index += 1;
      continue;
    }
    if (value === "--model-path") {
      args.modelPath = argv[index + 1] || "";
      index += 1;
      continue;
    }
    if (value === "--device") {
      args.device = argv[index + 1] || "auto";
      index += 1;
      continue;
    }
    if (value === "--dtype") {
      args.dtype = argv[index + 1] || "q4";
      index += 1;
      continue;
    }
    if (value === "--start-at") {
      args.startAt = Number(argv[++index]);
      continue;
    }
    if (value === "--report-attempt") {
      args.reportAttempt = true;
      continue;
    }
    if (value === "--prefer") {
      args.prefer = argv[index + 1] || "";
      index += 1;
    }
  }
  return args;
}

function writeJson(payload) {
  return new Promise((resolve, reject) => {
    process.stdout.write(`${JSON.stringify(payload)}\n`, (error) => {
      if (error) reject(error);
      else resolve();
    });
  });
}

function formatError(error) {
  if (error && error.stack) {
    return String(error.stack);
  }
  if (error && error.message) {
    return String(error.message);
  }
  return String(error);
}

function conciseError(error) {
  const firstLine = formatError(error)
    .split(/\r?\n/)
    .map((line) => line.trim())
    .find(Boolean);
  return String(firstLine || error || "unknown error").slice(0, 600);
}

export function parseProtocolRequestLine(rawLine) {
  if (rawLine.length > MAX_PROTOCOL_LINE_CHARS) {
    throw new Error("Protocol request line is too large.");
  }
  const line = rawLine.trim();
  if (!line) {
    return null;
  }
  let request;
  try {
    request = JSON.parse(line);
  } catch (error) {
    throw new Error(`Invalid JSON request: ${formatError(error)}`);
  }
  if (!request || typeof request !== "object" || Array.isArray(request)) {
    throw new Error("Protocol request must be a JSON object.");
  }
  return request;
}

function modelPathForTransformers(modelPath) {
  return String(modelPath || "").replaceAll("\\", "/");
}

function readAscii(buffer, offset, length) {
  return buffer.toString("ascii", offset, offset + length);
}

export function findChunk(buffer, chunkId) {
  let offset = 12;
  while (offset + 8 <= buffer.length) {
    const id = readAscii(buffer, offset, 4);
    const size = buffer.readUInt32LE(offset + 4);
    const dataOffset = offset + 8;
    const dataEnd = dataOffset + size;
    if (dataEnd > buffer.length) {
      throw new Error(
        `Invalid WAV file: ${id || "unknown"} chunk exceeds the file bounds.`,
      );
    }
    if (id === chunkId) {
      return { offset: dataOffset, size };
    }
    offset = dataEnd + (size % 2);
    if (offset > buffer.length && dataEnd !== buffer.length) {
      throw new Error(`Invalid WAV file: ${id || "unknown"} chunk padding is truncated.`);
    }
  }
  return null;
}

function decodePcmSample(buffer, byteOffset, bitsPerSample) {
  if (bitsPerSample === 8) {
    return (buffer.readUInt8(byteOffset) - 128) / 128;
  }
  if (bitsPerSample === 16) {
    return Math.max(-1, buffer.readInt16LE(byteOffset) / 32768);
  }
  if (bitsPerSample === 24) {
    const raw = buffer.readUIntLE(byteOffset, 3);
    const signed = raw & 0x800000 ? raw | 0xff000000 : raw;
    return Math.max(-1, signed / 8388608);
  }
  if (bitsPerSample === 32) {
    return Math.max(-1, buffer.readInt32LE(byteOffset) / 2147483648);
  }
  throw new Error(`Unsupported PCM WAV bit depth: ${bitsPerSample}`);
}

function decodeFloatSample(buffer, byteOffset, bitsPerSample) {
  if (bitsPerSample === 32) {
    return buffer.readFloatLE(byteOffset);
  }
  if (bitsPerSample === 64) {
    return buffer.readDoubleLE(byteOffset);
  }
  throw new Error(`Unsupported float WAV bit depth: ${bitsPerSample}`);
}

function readExtensibleFormatCode(buffer, fmt) {
  // Format tag 0xFFFE carries no encoding of its own: the encoding is the
  // first four bytes of the SubFormat GUID, which hold the format code the tag
  // would otherwise have. Treating the tag itself as PCM decoded a 32-bit
  // IEEE-float file as int32 -- 0.001 came back as 0.4571250081062317.
  if (fmt.size < EXTENSIBLE_FMT_BYTES) {
    throw new Error(
      `Invalid WAV file: extensible fmt chunk is ${fmt.size} bytes, ` +
        `expected at least ${EXTENSIBLE_FMT_BYTES}.`,
    );
  }
  const extensionSize = buffer.readUInt16LE(fmt.offset + 16);
  if (extensionSize < EXTENSIBLE_EXTENSION_BYTES) {
    throw new Error(
      `Invalid WAV file: extensible fmt extension is ${extensionSize} bytes, ` +
        `expected at least ${EXTENSIBLE_EXTENSION_BYTES}.`,
    );
  }
  const subFormat = buffer.readUInt32LE(fmt.offset + 24);
  if (subFormat !== WAVE_FORMAT_PCM && subFormat !== WAVE_FORMAT_IEEE_FLOAT) {
    throw new Error(`Unsupported WAV SubFormat: ${subFormat}. Use PCM or float WAV.`);
  }
  return subFormat;
}

function resampleLinear(audio, sourceRate, targetRate, targetLength) {
  if (sourceRate === targetRate) {
    return audio;
  }
  const output = new Float32Array(targetLength);
  const ratio = sourceRate / targetRate;
  for (let index = 0; index < targetLength; index += 1) {
    const position = index * ratio;
    const leftIndex = Math.floor(position);
    const rightIndex = Math.min(leftIndex + 1, audio.length - 1);
    const fraction = position - leftIndex;
    output[index] = audio[leftIndex] * (1 - fraction) + audio[rightIndex] * fraction;
  }
  return output;
}

function readWavFile(audioPath) {
  const file = openSync(audioPath, "r");
  try {
    const { size } = fstatSync(file);
    if (size > MAX_WAV_DATA_BYTES + MAX_WAV_CONTAINER_OVERHEAD_BYTES) {
      throw new Error("WAV file is too large for the local ONNX runtime.");
    }
    // Read only the measured bytes, even if another process appends during the read.
    const buffer = Buffer.allocUnsafe(size);
    let read = 0;
    while (read < size) {
      const count = readSync(file, buffer, read, size - read);
      if (count === 0) break;
      read += count;
    }
    return buffer.subarray(0, read);
  } finally {
    closeSync(file);
  }
}

export function decodeWavFile(audioPath, targetSampleRate) {
  const buffer = readWavFile(audioPath);
  if (
    buffer.length < 44 ||
    readAscii(buffer, 0, 4) !== "RIFF" ||
    readAscii(buffer, 8, 4) !== "WAVE"
  ) {
    throw new Error(
      "The ONNX runtime can decode WAV input only. Use a WAV benchmark sample or the app's last recording.",
    );
  }
  const riffEnd = buffer.readUInt32LE(4) + 8;
  if (riffEnd < 12 || riffEnd > buffer.length) {
    throw new Error("Invalid WAV file: RIFF size exceeds the file bounds.");
  }

  const fmt = findChunk(buffer, "fmt ");
  const data = findChunk(buffer, "data");
  if (!fmt || !data) {
    throw new Error("Invalid WAV file: missing fmt or data chunk.");
  }
  if (fmt.offset + fmt.size > riffEnd || data.offset + data.size > riffEnd) {
    throw new Error("Invalid WAV file: chunk exceeds the declared RIFF size.");
  }
  if (fmt.size < 16) {
    throw new Error("Invalid WAV file: fmt chunk is too small.");
  }

  const audioFormat = buffer.readUInt16LE(fmt.offset);
  const channelCount = buffer.readUInt16LE(fmt.offset + 2);
  const sampleRate = buffer.readUInt32LE(fmt.offset + 4);
  const blockAlign = buffer.readUInt16LE(fmt.offset + 12);
  const bitsPerSample = buffer.readUInt16LE(fmt.offset + 14);
  if (channelCount <= 0 || blockAlign <= 0) {
    throw new Error("Invalid WAV file: channel count or block alignment is zero.");
  }
  if (data.size > MAX_WAV_DATA_BYTES) {
    throw new Error("WAV input is too large for the local ONNX runtime.");
  }
  if (!Number.isInteger(blockAlign / channelCount)) {
    throw new Error("Invalid WAV file: block alignment does not match channel count.");
  }
  const bytesPerSample = Math.ceil(bitsPerSample / 8);
  const bytesPerChannel = blockAlign / channelCount;
  if (bytesPerSample <= 0 || bytesPerChannel < bytesPerSample) {
    throw new Error("Invalid WAV file: sample width exceeds block alignment.");
  }
  const frameCount = Math.floor(data.size / blockAlign);
  if (data.size % blockAlign !== 0) {
    throw new Error("Invalid WAV file: data chunk ends with a partial audio frame.");
  }
  const sampleFormat =
    audioFormat === WAVE_FORMAT_EXTENSIBLE
      ? readExtensibleFormatCode(buffer, fmt)
      : audioFormat;
  const isPcm = sampleFormat === WAVE_FORMAT_PCM;
  const isFloat = sampleFormat === WAVE_FORMAT_IEEE_FLOAT;
  if (!isPcm && !isFloat) {
    throw new Error(`Unsupported WAV encoding: ${audioFormat}. Use PCM or float WAV.`);
  }
  const supportedBits = isFloat ? [32, 64] : [8, 16, 24, 32];
  if (!supportedBits.includes(bitsPerSample)) {
    throw new Error(`Unsupported WAV bit depth: ${bitsPerSample}.`);
  }
  if (frameCount <= 0) {
    throw new Error("Invalid WAV file: data chunk contains no complete audio frame.");
  }
  if (frameCount > MAX_WAV_FRAMES) {
    throw new Error("WAV input contains too many audio frames.");
  }
  if (sampleRate < MIN_WAV_SAMPLE_RATE) {
    throw new Error(
      `The WAV file declares a sample rate of ${sampleRate} Hz. ` +
      `The local ONNX runtime requires at least ${MIN_WAV_SAMPLE_RATE} Hz.`,
    );
  }
  if (!Number.isSafeInteger(targetSampleRate) || targetSampleRate <= 0) {
    throw new Error(`Invalid target sample rate: ${targetSampleRate}.`);
  }
  const targetFrames = Math.max(1, Math.round(frameCount * targetSampleRate / sampleRate));
  if (targetFrames > MAX_WAV_FRAMES) {
    throw new Error(`WAV input contains too many frames at ${targetSampleRate} Hz.`);
  }
  const mono = new Float32Array(frameCount);

  for (let frame = 0; frame < frameCount; frame += 1) {
    const frameOffset = data.offset + frame * blockAlign;
    let sum = 0;
    for (let channel = 0; channel < channelCount; channel += 1) {
      const sampleOffset = frameOffset + channel * bytesPerChannel;
      const sample = isFloat
        ? decodeFloatSample(buffer, sampleOffset, bitsPerSample)
        : decodePcmSample(buffer, sampleOffset, bitsPerSample);
      sum += Number.isFinite(sample) ? sample : 0;
    }
    mono[frame] = Math.max(-1, Math.min(1, sum / channelCount));
  }

  return resampleLinear(mono, sampleRate, targetSampleRate, targetFrames);
}

function findQuietestSplitPoint(audio, start, end, windowSamples) {
  let bestIndex = start;
  let bestEnergy = Infinity;
  const step = Math.max(1, Math.floor(windowSamples / 2));
  for (let index = start; index < end; index += step) {
    const windowEnd = Math.min(index + windowSamples, end);
    if (windowEnd <= index) {
      break;
    }
    let energy = 0;
    for (let sampleIndex = index; sampleIndex < windowEnd; sampleIndex += 1) {
      const sample = audio[sampleIndex] || 0;
      energy += sample * sample;
    }
    energy /= windowEnd - index;
    if (energy < bestEnergy) {
      bestEnergy = energy;
      bestIndex = index + Math.floor((windowEnd - index) / 2);
    }
  }
  return bestIndex;
}

function splitAudioAtQuietBoundaries(audio, sampleRate, maxChunkSeconds) {
  const maxSamples = Math.max(1, Math.round(maxChunkSeconds * sampleRate));
  if (audio.length <= maxSamples) {
    return [audio];
  }

  const boundaryContextSamples = Math.max(
    1,
    Math.round(GRANITE_BOUNDARY_CONTEXT_SECONDS * sampleRate),
  );
  const chunks = [];
  let offset = 0;
  while (offset < audio.length) {
    const hardEnd = Math.min(offset + maxSamples, audio.length);
    if (hardEnd >= audio.length) {
      chunks.push(audio.slice(offset, audio.length));
      break;
    }

    const searchStart = Math.max(offset + 1, hardEnd - boundaryContextSamples);
    const splitPoint = findQuietestSplitPoint(
      audio,
      searchStart,
      hardEnd,
      GRANITE_MIN_ENERGY_WINDOW_SAMPLES,
    );
    const safeSplitPoint = Math.max(offset + 1, Math.min(splitPoint, audio.length));
    chunks.push(audio.slice(offset, safeSplitPoint));
    offset = safeSplitPoint;
  }
  return chunks;
}

async function hasWebGpuAdapter() {
  const gpu = globalThis.navigator?.gpu;
  if (!gpu) {
    return false;
  }
  try {
    const adapter = await gpu.requestAdapter();
    return Boolean(adapter);
  } catch {
    return false;
  }
}

export function resolveDevice(
  requestedDevice,
  preferredDevice = "",
  platform = process.platform,
) {
  const requested = String(requestedDevice || "auto").toLowerCase();
  if (requested === "wasm") {
    throw new Error(
      "The Transformers.js Node runtime does not support device \"wasm\". Use \"cpu\" for CPU inference.",
    );
  }

  const gpuDevices = ["webgpu"];
  if (platform === "win32") {
    gpuDevices.push("dml");
  }

  if (requested === "gpu") {
    return gpuDevices;
  }

  if (["webgpu", "dml", "cpu"].includes(requested)) {
    return [requested];
  }

  if (requested !== "auto") {
    throw new Error(
      `Unsupported device policy: "${requestedDevice}". Use auto, gpu, webgpu, dml, or cpu.`,
    );
  }

  const devices = [];
  devices.push(...gpuDevices);
  devices.push("cpu");

  // Only "auto" consults the measurement: a pinned policy above is the user's
  // own decision and returns before this. An unknown or absent preference is
  // ignored rather than rejected -- it reaches here from a settings file, and
  // refusing it would make a stale entry fail every load instead of costing
  // nothing.
  const preferred = String(preferredDevice || "").toLowerCase();
  if (!devices.includes(preferred)) {
    return devices;
  }
  return [preferred, ...devices.filter((device) => device !== preferred)];
}

// IBM's 5.0 package: only the audio encoder is a plain q4 file, the embedding
// and the decoder are q4f16 (4-bit weights, fp16 activations).
function graniteDtype(dtype) {
  return {
    embed_tokens: "q4f16",
    audio_encoder: dtype,
    decoder_model_merged: "q4f16",
  };
}

const GRANITE_LANGUAGE_NAMES = {
  de: "German",
  en: "English",
  es: "Spanish",
  fr: "French",
  ja: "Japanese",
  pt: "Portuguese",
};

// Measured on 25 German and 25 English FLEURS clips (docs/agents/local-models-and-downloads.md):
// the 4.x-era "transcribe the <language> speech into a written format" prompt
// made 5.0 paraphrase (German 15.0 % WER), IBM's punctuation prompt gave 3.5 %.
// With a chosen language IBM's documented language-ID prefix is added, which
// measured the same; Auto uses the plain punctuation prompt.
const GRANITE_PUNCTUATION_PROMPT =
  "transcribe the speech with proper punctuation and capitalization.";

function granitePrompt(language) {
  const languageName = GRANITE_LANGUAGE_NAMES[language];
  if (languageName) {
    return `<|audio|>The speech is in ${languageName}. Transcribe it exactly; do not translate. ${GRANITE_PUNCTUATION_PROMPT}`;
  }
  return `<|audio|>${GRANITE_PUNCTUATION_PROMPT}`;
}

function joinTranscriptChunks(texts) {
  return texts
    .map((text) => String(text || "").trim())
    .filter(Boolean)
    .join(" ")
    .replace(/\s+([,.;:!?])/g, "$1");
}

async function transcribeGraniteChunk(processor, model, audio, language, maxNewTokens) {
  const messages = [
    {
      role: "user",
      content: granitePrompt(language || ""),
    },
  ];
  const prompt = processor.apply_chat_template(messages, {
    add_generation_prompt: false,
    tokenize: false,
  });
  const inputs = await processor(prompt, audio);
  const generatedIds = await model.generate({
    ...inputs,
    max_new_tokens: maxNewTokens || 1024,
  });
  const inputLength = inputs.input_ids.dims.at(-1);
  const generatedTexts = processor.batch_decode(
    generatedIds.slice(null, [inputLength, null]),
    { skip_special_tokens: true },
  );
  return String(generatedTexts?.[0] || "");
}

async function loadRuntimeForDevice(options, device, webgpuAvailable) {
  const modelPath = modelPathForTransformers(options.modelPath);
  const accelerated = ["webgpu", "dml"].includes(device);
  const runtimeWebGpuAvailable = webgpuAvailable || device === "webgpu";

  const legacyCohere = options.model === "cohere-transcribe-03-2026";
  const cohereV2 = options.model === "cohere-transcribe-2.0-nano" ||
    options.model === "cohere-transcribe-2.0";
  if (legacyCohere || cohereV2) {
    const transcriber = await pipeline(
      "automatic-speech-recognition",
      modelPath,
      { dtype: options.dtype, device },
    );
    return {
      device,
      gpuAvailable: accelerated,
      webgpuAvailable: runtimeWebGpuAvailable,
      dispose: () => transcriber.dispose(),
      async transcribe(request) {
        // Cohere v2 detects a language in each part when none is given.
        // It uses the export's generation limit and transcript style.
        const language = request.language;
        const options = legacyCohere
          ? { max_new_tokens: request.maxNewTokens || 1024, language: language || "en" }
          : language ? { language } : {};
        const result = await transcriber(request.audio, options);
        return typeof result === "string" ? result : String(result?.text || "");
      },
    };
  }

  if (GRANITE_PIPELINE_MODELS.has(options.model)) {
    const processor = await AutoProcessor.from_pretrained(modelPath);
    const model = await GraniteSpeechForConditionalGeneration.from_pretrained(
      modelPath,
      { dtype: graniteDtype(options.dtype), device },
    );
    return {
      device,
      gpuAvailable: accelerated,
      webgpuAvailable: runtimeWebGpuAvailable,
      dispose: () => model.dispose(),
      async transcribe(request) {
        const audio = request.audio;
        const audioChunks = splitAudioAtQuietBoundaries(
          audio,
          TARGET_SAMPLE_RATE,
          GRANITE_MAX_CHUNK_SECONDS,
        );
        const chunkTexts = [];
        for (const chunk of audioChunks) {
          chunkTexts.push(
            await transcribeGraniteChunk(
              processor,
              model,
              chunk,
              request.language || "",
              request.maxNewTokens,
            ),
          );
        }
        return joinTranscriptChunks(chunkTexts);
      },
    };
  }

  throw new Error(`Unsupported model: ${options.model}`);
}

async function runServer(options) {
  let runtime;
  let candidateDevices = [];
  const runtimeIndex = options.startAt;
  try {
    await loadRuntimeDependencies();
    const webgpuAvailable = await hasWebGpuAdapter();
    candidateDevices = resolveDevice(options.device, options.prefer);
    const device = candidateDevices[runtimeIndex];
    if (!device) throw new Error("No remaining inference device.");
    if (options.reportAttempt) {
      await writeJson({
        type: "device-attempt", device,
        retryLoad: runtimeIndex + 1 < candidateDevices.length,
      });
    }
    runtime = await loadRuntimeForDevice(options, device, webgpuAvailable);
  } catch (error) {
    // A failed load may leave an encoder session alive without returning
    // a pipeline to dispose. Only the parent can retry in a clean process.
    const device = candidateDevices[runtimeIndex];
    await writeJson({
      type: "ready", ok: false, error: formatError(error),
      retryLoad: runtimeIndex + 1 < candidateDevices.length,
      fallbackErrors: device ? [`${device}: ${conciseError(error)}`] : [],
    });
    return 1;
  }
  await writeJson({
    type: "ready",
    ok: true,
    model: options.model,
    device: runtime.device,
    gpuAvailable: runtime.gpuAvailable,
    webgpuAvailable: runtime.webgpuAvailable,
    fallbackErrors: [],
  });

  // The async iterator provides strict request serialization. A second stdin
  // line cannot enter inference until the first request has produced its
  // response.
  const lines = createInterface({ input: process.stdin, crlfDelay: Infinity });
  for await (const rawLine of lines) {
    let request;
    try {
      request = parseProtocolRequestLine(rawLine);
    } catch (error) {
      await writeJson({ ok: false, error: formatError(error) });
      continue;
    }
    if (request === null) {
      continue;
    }

    if (request.command === "shutdown") {
      break;
    }

    if (request.command !== "transcribe") {
      await writeJson({
        id: request.id,
        ok: false,
        error: `Unsupported command: ${request.command}`,
      });
      continue;
    }

    let audio;
    try {
      audio = decodeWavFile(request.audioPath, TARGET_SAMPLE_RATE);
    } catch (error) {
      await writeJson({ id: request.id, ok: false, error: formatError(error) });
      continue;
    }

    let text;
    try {
      text = await runtime.transcribe({ ...request, audio });
    } catch (error) {
      let deviceError = `${runtime.device}: ${conciseError(error)}`;
      // The failed child is never reused. Do not make the next device
      // wait through the full request timeout for an unsettled release.
      let timer;
      try {
        await Promise.race([
          runtime.dispose(),
          new Promise((_, reject) => {
            timer = setTimeout(
              () => reject(new Error("release timed out")),
              FAILED_RUNTIME_RELEASE_MS,
            );
          }),
        ]);
      } catch (disposeError) {
        deviceError += ` (release: ${conciseError(disposeError)})`;
      } finally {
        clearTimeout(timer);
      }
      // Model disposal releases sessions. An interrupted generation can
      // leave GPU output tensors behind even after the sessions are gone.
      // Only the parent can retry on the next device in a fresh process.
      await writeJson({
        id: request.id,
        ok: false,
        error: formatError(error),
        runtimeFailed: true,
        retryLoad: runtimeIndex + 1 < candidateDevices.length,
        fallbackErrors: [deviceError],
      });
      return 1;
    }

    await writeJson({
      id: request.id,
      ok: true,
      text,
      device: runtime.device,
      gpuAvailable: runtime.gpuAvailable,
      webgpuAvailable: runtime.webgpuAvailable,
      fallbackErrors: [],
    });
  }
  return 0;
}

async function main() {
  const args = parseArgs(process.argv.slice(2));
  if (!args.server) {
    await writeJson({ ok: false, error: "Only --server mode is supported." });
    process.exitCode = 2;
    return;
  }

  // WebGPU's native handles can keep the event loop alive after shutdown or
  // stdin EOF (including when the parent crashes). Wait for the final write
  // first: pipes on POSIX are asynchronous and process.exit can truncate them.
  process.exit(await runServer(args));
}

if (
  !process.execArgv.includes("-e") &&
  process.argv[1] &&
  import.meta.url === pathToFileURL(process.argv[1]).href
) {
  await main();
}
