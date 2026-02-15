const startBtn = document.getElementById("start-btn");
const stopBtn = document.getElementById("stop-btn");
const submitBtn = document.getElementById("submit-btn");
const rerecordBtn = document.getElementById("rerecord-btn");
const preview = document.getElementById("preview");
const previewLive = document.getElementById("preview-live");
const timerLabel = document.getElementById("timer");
const statusLabel = document.getElementById("status");
const previewStatusLabel = document.getElementById("preview-status");
const progressBar = document.getElementById("upload-progress");
const guestNameInput = document.getElementById("guest-name");

const MAX_SECONDS = window.APP_CONFIG.maxSeconds;
const CAMERA_DETECTED = window.APP_CONFIG.cameraDetected;
const CAMERA_USABLE = window.APP_CONFIG.cameraUsable;

let startedAt = null;
let timerInterval = null;
let hasStoppedRecording = false;

function setStatus(text, isError = false) {
  statusLabel.textContent = text;
  statusLabel.classList.toggle("error", isError);
}

function setPreviewStatus(text, isError = false) {
  previewStatusLabel.textContent = text;
  previewStatusLabel.classList.toggle("error", isError);
}


function startLivePreview() {
  if (!CAMERA_USABLE || !previewLive) {
    return;
  }

  preview.hidden = true;
  previewLive.hidden = false;
  previewLive.src = `/host-record/live?ts=${Date.now()}`;
}

function stopLivePreview() {
  if (!previewLive) {
    return;
  }
  previewLive.removeAttribute("src");
  previewLive.hidden = true;
}

function updateButtonsForReady() {
  startBtn.disabled = false;
  stopBtn.disabled = true;
  rerecordBtn.disabled = true;
  submitBtn.disabled = true;
}

function startTimer() {
  startedAt = Date.now();
  timerInterval = setInterval(() => {
    const elapsed = (Date.now() - startedAt) / 1000;
    const remaining = Math.max(0, MAX_SECONDS - elapsed);
    timerLabel.textContent = `${remaining.toFixed(1)}s remaining`;
    if (remaining <= 0) {
      stopRecording();
    }
  }, 100);
}

function stopTimer() {
  if (timerInterval) {
    clearInterval(timerInterval);
    timerInterval = null;
  }
}

async function postForm(url, body = null) {
  const response = await fetch(url, {
    method: "POST",
    body,
  });

  if (!response.ok) {
    let detail = response.statusText;
    try {
      const payload = await response.json();
      detail = payload.detail || detail;
    } catch (_err) {
      // ignore parse error
    }
    throw new Error(detail);
  }

  return response.json();
}

async function startRecording() {
  try {
    progressBar.hidden = true;
    await postForm("/host-record/start");
    hasStoppedRecording = false;

    startBtn.disabled = true;
    stopBtn.disabled = false;
    rerecordBtn.disabled = true;
    submitBtn.disabled = true;

    preview.srcObject = null;
    preview.removeAttribute("src");
    preview.load();
    startLivePreview();

    setStatus("Recording started on Raspberry Pi camera + microphone...");
    setPreviewStatus("Camera recording in progress...");
    startTimer();
  } catch (err) {
    setStatus(`Could not start host recording: ${err.message}`, true);
    setPreviewStatus("Camera detection failed. Check Raspberry Pi camera connection.", true);
  }
}

async function stopRecording() {
  if (!stopBtn.disabled) {
    stopBtn.disabled = true;
  }

  stopTimer();

  try {
    const payload = await postForm("/host-record/stop");
    hasStoppedRecording = true;

    stopLivePreview();
    preview.hidden = false;
    preview.srcObject = null;
    preview.src = payload.preview_url;
    preview.muted = false;
    preview.controls = true;
    preview.play().catch(() => {});

    startBtn.disabled = true;
    rerecordBtn.disabled = false;
    submitBtn.disabled = false;
    timerLabel.textContent = `${MAX_SECONDS.toFixed(1)}s remaining`;
    setStatus("Review your Raspberry Pi recording, then submit.");
    setPreviewStatus("Camera detection successful. Showing latest captured preview.");
  } catch (err) {
    timerLabel.textContent = `${MAX_SECONDS.toFixed(1)}s remaining`;
    setStatus(`Could not stop recording: ${err.message}`, true);
    updateButtonsForReady();
  }
}

async function resetRecorder() {
  stopTimer();
  try {
    await postForm("/host-record/reset");
  } catch (_err) {
    // keep resetting UI even if backend was already clean
  }

  hasStoppedRecording = false;
  preview.hidden = true;
  preview.srcObject = null;
  preview.removeAttribute("src");
  preview.load();
  startLivePreview();

  timerLabel.textContent = `${MAX_SECONDS.toFixed(1)}s remaining`;
  updateButtonsForReady();
  setStatus("Ready. Press Record to use Raspberry Pi camera and microphone.");
  setPreviewStatus(
    CAMERA_USABLE
      ? "Camera detection successful. Ready for a new recording preview."
      : "Camera preview unavailable. Start recording to verify camera access.",
    !CAMERA_USABLE
  );
}

async function submitRecording() {
  if (!hasStoppedRecording) {
    setStatus("Stop recording before submitting.", true);
    return;
  }

  const formData = new FormData();
  formData.append("guest_name", guestNameInput.value.trim());

  progressBar.hidden = false;
  progressBar.value = 35;
  submitBtn.disabled = true;

  try {
    await postForm("/host-record/submit", formData);
    progressBar.value = 100;
    setStatus("Saved to Raspberry Pi successfully. Thank you!");
    updateButtonsForReady();
  } catch (err) {
    progressBar.value = 0;
    submitBtn.disabled = false;
    setStatus(`Submit failed: ${err.message}`, true);
  }
}

startBtn.addEventListener("click", startRecording);
stopBtn.addEventListener("click", stopRecording);
rerecordBtn.addEventListener("click", resetRecorder);
submitBtn.addEventListener("click", submitRecording);

updateButtonsForReady();
preview.hidden = true;
startLivePreview();
setStatus("Ready. Press Record to use Raspberry Pi camera and microphone.");
setPreviewStatus(
  CAMERA_USABLE
    ? "Camera detection successful. Live preview appears straight away."
    : "Camera preview unavailable. Start recording to verify camera access.",
  !CAMERA_USABLE
);
