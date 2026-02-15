const startBtn = document.getElementById("start-btn");
const stopBtn = document.getElementById("stop-btn");
const submitBtn = document.getElementById("submit-btn");
const rerecordBtn = document.getElementById("rerecord-btn");
const preview = document.getElementById("preview");
const timerLabel = document.getElementById("timer");
const progressBar = document.getElementById("upload-progress");
const guestNameInput = document.getElementById("guest-name");
const statusLabel = document.getElementById("status");

const COUNTDOWN_SECONDS = Number(window.APP_CONFIG.maxSeconds || 30);

let mediaStream = null;
let mediaRecorder = null;
let recordedChunks = [];
let recordedBlob = null;
let startedAt = null;
let timerInterval = null;
let isRecording = false;

function setStatus(text, isError = false) {
  if (statusLabel) {
    statusLabel.textContent = text;
    statusLabel.classList.toggle("error", isError);
  }
  console[isError ? "error" : "log"](text);
}

function updateButtonsForReady() {
  startBtn.disabled = false;
  stopBtn.disabled = true;
  rerecordBtn.disabled = true;
  submitBtn.disabled = true;
}

function stopTimer() {
  if (timerInterval) {
    clearInterval(timerInterval);
    timerInterval = null;
  }
}

function startTimer() {
  stopTimer();
  startedAt = Date.now();
  timerInterval = setInterval(() => {
    const elapsed = (Date.now() - startedAt) / 1000;
    const remaining = Math.max(0, COUNTDOWN_SECONDS - elapsed);
    timerLabel.textContent = `${Math.ceil(remaining)}s`;
    if (remaining <= 0 && isRecording) {
      stopRecording();
    }
  }, 200);
}

function detectMimeType() {
  const preferred = [
    "video/mp4;codecs=h264,aac",
    "video/mp4",
    "video/webm;codecs=vp9,opus",
    "video/webm;codecs=vp8,opus",
    "video/webm",
  ];

  for (const mime of preferred) {
    if (window.MediaRecorder && MediaRecorder.isTypeSupported(mime)) {
      return mime;
    }
  }
  return "";
}

async function ensureMediaStream() {
  if (mediaStream) {
    return mediaStream;
  }

  if (!window.isSecureContext) {
    throw new Error(
      "Camera requires a secure context (HTTPS). Open this page over HTTPS or use localhost."
    );
  }

  if (!navigator.mediaDevices) {
    throw new Error(
      "Camera API is unavailable. Try Chrome, Safari, or Edge, and avoid in-app browsers (Facebook/Instagram)."
    );
  }

  if (!navigator.mediaDevices.getUserMedia) {
    throw new Error(
      "This browser does not expose getUserMedia. Try opening this page in Chrome, Safari, or Edge."
    );
  }

  const mediaConstraints = [
    {
      constraints: { video: true, audio: true },
    },
    {
      constraints: { video: true, audio: false },
      warning: "Microphone not detected. Recording video without audio.",
    },
    {
      constraints: { video: { facingMode: { ideal: "user" } }, audio: true },
    },
    {
      constraints: { video: { facingMode: { ideal: "environment" } }, audio: true },
    },
  ];

  let lastError = null;

  for (const candidate of mediaConstraints) {
    try {
      mediaStream = await navigator.mediaDevices.getUserMedia(candidate.constraints);
      if (candidate.warning) {
        setStatus(candidate.warning);
      }
      break;
    } catch (error) {
      lastError = error;
    }
  }

  if (!mediaStream) {
    const normalizedErrorName = String(lastError?.name || "").toLowerCase();
    if (normalizedErrorName.includes("notfound") || normalizedErrorName.includes("overconstrained")) {
      throw new Error(
        "No camera was found. If this is a laptop/desktop kiosk, connect a webcam or use a phone with a camera."
      );
    }
    throw lastError || new Error("No camera/microphone device found.");
  }

  preview.srcObject = mediaStream;
  preview.hidden = false;
  preview.muted = true;
  preview.defaultMuted = true;
  preview.playsInline = true;

  try {
    await preview.play();
  } catch (_error) {
    // User interaction may be required in some browsers.
  }

  return mediaStream;
}

async function startRecording() {
  if (isRecording) {
    return;
  }

  const mimeType = detectMimeType();
  if (!mimeType) {
    setStatus("This browser cannot record video. Please use Chrome, Safari, or Edge.", true);
    return;
  }

  try {
    await ensureMediaStream();
    recordedChunks = [];
    recordedBlob = null;

    mediaRecorder = new MediaRecorder(mediaStream, { mimeType });
    mediaRecorder.ondataavailable = (event) => {
      if (event.data && event.data.size > 0) {
        recordedChunks.push(event.data);
      }
    };

    mediaRecorder.onstop = async () => {
      const blobType = mimeType.startsWith("video/mp4") ? "video/mp4" : "video/webm";
      recordedBlob = new Blob(recordedChunks, { type: blobType });
      preview.srcObject = null;
      preview.src = URL.createObjectURL(recordedBlob);
      preview.loop = true;
      preview.muted = true;
      preview.defaultMuted = true;
      await preview.play().catch(() => {});

      startBtn.disabled = false;
      stopBtn.disabled = true;
      rerecordBtn.disabled = false;
      submitBtn.disabled = false;
      timerLabel.textContent = "0s";
      setStatus("Recording complete. Review and submit.");
    };

    mediaRecorder.start(250);
    isRecording = true;
    progressBar.hidden = true;
    progressBar.value = 0;

    startBtn.disabled = true;
    stopBtn.disabled = false;
    rerecordBtn.disabled = true;
    submitBtn.disabled = true;
    timerLabel.textContent = `${COUNTDOWN_SECONDS}s`;
    setStatus("Recording...");
    startTimer();
  } catch (error) {
    setStatus(`Could not start camera/microphone: ${error.message}`, true);
    updateButtonsForReady();
  }
}

function stopRecording() {
  if (!isRecording || !mediaRecorder) {
    return;
  }

  stopTimer();
  isRecording = false;

  if (mediaRecorder.state !== "inactive") {
    mediaRecorder.stop();
  }
}

async function rerecord() {
  stopTimer();
  recordedChunks = [];
  recordedBlob = null;
  preview.removeAttribute("src");
  preview.srcObject = null;

  if (mediaStream) {
    preview.srcObject = mediaStream;
    await preview.play().catch(() => {});
  }

  timerLabel.textContent = `${COUNTDOWN_SECONDS}s`;
  updateButtonsForReady();
  setStatus("Ready. Press Record to capture your message.");
}

async function submitRecording() {
  if (!recordedBlob) {
    setStatus("Please record a video first.", true);
    return;
  }

  const elapsedSeconds = startedAt ? (Date.now() - startedAt) / 1000 : COUNTDOWN_SECONDS;
  const durationSeconds = Math.max(0.1, Math.min(COUNTDOWN_SECONDS, elapsedSeconds));

  const extension = recordedBlob.type === "video/mp4" ? "mp4" : "webm";
  const file = new File([recordedBlob], `guest-recording.${extension}`, {
    type: recordedBlob.type,
  });

  const formData = new FormData();
  formData.append("video", file);
  formData.append("duration_seconds", durationSeconds.toFixed(2));
  formData.append("guest_name", (guestNameInput?.value || "").trim());

  progressBar.hidden = false;
  progressBar.value = 40;
  submitBtn.disabled = true;

  try {
    const response = await fetch("/upload", {
      method: "POST",
      body: formData,
    });

    if (!response.ok) {
      let detail = response.statusText;
      try {
        const payload = await response.json();
        detail = payload.detail || detail;
      } catch (_err) {
        // ignore parse errors
      }
      throw new Error(detail);
    }

    progressBar.value = 100;
    setStatus("Saved successfully. Thank you!");
    updateButtonsForReady();
    timerLabel.textContent = `${COUNTDOWN_SECONDS}s`;
  } catch (error) {
    progressBar.value = 0;
    submitBtn.disabled = false;
    setStatus(`Submit failed: ${error.message}`, true);
  }
}

startBtn.addEventListener("click", startRecording);
stopBtn.addEventListener("click", stopRecording);
rerecordBtn.addEventListener("click", rerecord);
submitBtn.addEventListener("click", submitRecording);

updateButtonsForReady();
preview.hidden = false;
timerLabel.textContent = `${COUNTDOWN_SECONDS}s`;
setStatus("Ready. Press Record to capture video from your camera.");
