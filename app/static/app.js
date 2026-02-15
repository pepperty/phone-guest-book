const startBtn = document.getElementById("start-btn");
const stopBtn = document.getElementById("stop-btn");
const submitBtn = document.getElementById("submit-btn");
const rerecordBtn = document.getElementById("rerecord-btn");
const preview = document.getElementById("preview");
const previewLive = document.getElementById("preview-live");
const timerLabel = document.getElementById("timer");
const progressBar = document.getElementById("upload-progress");

const COUNTDOWN_SECONDS = Number(window.APP_CONFIG.maxSeconds || 30);
const CAMERA_USABLE = window.APP_CONFIG.cameraUsable;

let startedAt = null;
let timerInterval = null;
let hasStoppedRecording = false;
let isStartingRecording = false;
let isStoppingRecording = false;

function setStatus(text, isError = false) {
  console[isError ? "error" : "log"](text);
}

function setPreviewStatus(text, isError = false) {
  console[isError ? "error" : "log"](text);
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

async function showRecordedPreview(playbackRate = 1) {
  stopLivePreview();
  preview.hidden = false;
  preview.srcObject = null;
  preview.src = `/host-record/preview?ts=${Date.now()}`;
  preview.loop = true;
  preview.muted = true;
  preview.defaultMuted = true;
  preview.playbackRate = playbackRate;

  try {
    await preview.play();
  } catch (_err) {
    // Autoplay can be blocked by browser policies.
  }
}

function updateButtonsForReady() {
  startBtn.disabled = false;
  stopBtn.disabled = true;
  rerecordBtn.disabled = true;
  submitBtn.disabled = true;
}

function startTimer() {
  stopTimer();
  startedAt = Date.now();
  timerInterval = setInterval(() => {
    const elapsed = (Date.now() - startedAt) / 1000;
    const remaining = Math.max(0, COUNTDOWN_SECONDS - elapsed);
    timerLabel.textContent = `${Math.ceil(remaining)}s`;
    if (remaining <= 0) {
      stopRecording(true);
    }
  }, 200);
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
  if (isStartingRecording || isStoppingRecording) {
    return;
  }

  isStartingRecording = true;
  startBtn.disabled = true;

  try {
    progressBar.hidden = true;
    progressBar.value = 0;
    await postForm("/host-record/start");
    hasStoppedRecording = false;

    startBtn.disabled = true;
    stopBtn.disabled = false;
    rerecordBtn.disabled = true;
    submitBtn.disabled = true;

    preview.srcObject = null;
    preview.removeAttribute("src");
    preview.load();
    stopLivePreview();
    preview.hidden = true;

    timerLabel.textContent = `${COUNTDOWN_SECONDS}s`;
    startTimer();
  } catch (err) {
    setStatus(`Could not start host recording: ${err.message}`, true);
    setPreviewStatus("Camera detection failed. Check Raspberry Pi camera connection.", true);
    updateButtonsForReady();
  } finally {
    isStartingRecording = false;
  }
}

async function stopRecording(autoSubmit = false) {
  if (isStoppingRecording) {
    return;
  }

  isStoppingRecording = true;
  if (!stopBtn.disabled) {
    stopBtn.disabled = true;
  }

  stopTimer();

  try {
    const payload = await postForm("/host-record/stop");
    hasStoppedRecording = true;

    await showRecordedPreview(5);

    startBtn.disabled = false;
    rerecordBtn.disabled = false;
    submitBtn.disabled = false;
    timerLabel.textContent = "0s";
    setStatus(`Saved recording #${payload.recording_id} to Raspberry Pi.`);
    setPreviewStatus("Recording complete. Playback preview is now shown at 5x speed.");

    if (autoSubmit) {
      await submitRecording(true);
    }
  } catch (err) {
    timerLabel.textContent = `${COUNTDOWN_SECONDS}s`;
    setStatus(`Could not stop recording: ${err.message}`, true);
    updateButtonsForReady();
  } finally {
    isStoppingRecording = false;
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

  timerLabel.textContent = `${COUNTDOWN_SECONDS}s`;
  updateButtonsForReady();
  setStatus("Ready. Press Record to use Raspberry Pi camera and microphone.");
  setPreviewStatus(
    CAMERA_USABLE
      ? "Camera detection successful. Ready for a new recording preview."
      : "Camera preview unavailable. Start recording to verify camera access.",
    !CAMERA_USABLE
  );
}

async function submitRecording(autoSubmit = false) {
  if (autoSubmit) {
    return;
  }

  if (!hasStoppedRecording) {
    setStatus("Stop recording before submitting.", true);
    return;
  }

  const formData = new FormData();
  formData.append("guest_name", "");

  progressBar.hidden = false;
  progressBar.value = 35;
  submitBtn.disabled = true;

  try {
    await postForm("/host-record/submit", formData);
    progressBar.value = 100;
    setStatus(autoSubmit ? "Auto-saved successfully." : "Saved to Raspberry Pi successfully. Thank you!");
    updateButtonsForReady();
    timerLabel.textContent = `${COUNTDOWN_SECONDS}s`;
  } catch (err) {
    progressBar.value = 0;
    submitBtn.disabled = false;
    setStatus(`Submit failed: ${err.message}`, true);
  }
}

startBtn.addEventListener("click", startRecording);
stopBtn.addEventListener("click", () => stopRecording(false));
rerecordBtn.addEventListener("click", resetRecorder);
submitBtn.addEventListener("click", () => submitRecording(false));

updateButtonsForReady();
preview.hidden = true;
timerLabel.textContent = `${COUNTDOWN_SECONDS}s`;
startLivePreview();
setStatus("Ready. Press Record to use Raspberry Pi camera and microphone.");
setPreviewStatus(
  CAMERA_USABLE
    ? "Camera detection successful. Live preview appears straight away."
    : "Camera preview unavailable. Start recording to verify camera access.",
  !CAMERA_USABLE
);
