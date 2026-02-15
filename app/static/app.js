const startBtn = document.getElementById("start-btn");
const stopBtn = document.getElementById("stop-btn");
const submitBtn = document.getElementById("submit-btn");
const rerecordBtn = document.getElementById("rerecord-btn");
const preview = document.getElementById("preview");
const timerLabel = document.getElementById("timer");
const statusLabel = document.getElementById("status");
const progressBar = document.getElementById("upload-progress");
const guestNameInput = document.getElementById("guest-name");

const MAX_SECONDS = window.APP_CONFIG.maxSeconds;

let stream = null;
let mediaRecorder = null;
let chunks = [];
let blob = null;
let startedAt = null;
let timerInterval = null;
let chosenMimeType = "video/webm";
let selectedDevices = { videoId: null, audioId: null };

function setStatus(text, isError = false) {
  statusLabel.textContent = text;
  statusLabel.classList.toggle("error", isError);
}

function pickMimeType() {
  const candidates = [
    "video/mp4;codecs=h264,aac",
    "video/mp4",
    "video/webm;codecs=vp9,opus",
    "video/webm;codecs=vp8,opus",
    "video/webm",
  ];

  for (const candidate of candidates) {
    if (MediaRecorder.isTypeSupported(candidate)) {
      return candidate;
    }
  }
  return "video/webm";
}


async function detectInputDevices() {
  const devices = await navigator.mediaDevices.enumerateDevices();
  const videoInputs = devices.filter((device) => device.kind === "videoinput");
  const audioInputs = devices.filter((device) => device.kind === "audioinput");

  selectedDevices = {
    videoId: videoInputs[0]?.deviceId ?? null,
    audioId: audioInputs[0]?.deviceId ?? null,
  };

  const cameraLabel = videoInputs[0]?.label || "camera unavailable";
  const micLabel = audioInputs[0]?.label || "microphone unavailable";
  setStatus(`Ready to record. Camera: ${cameraLabel}. Microphone: ${micLabel}.`);
}

async function initStream() {
  if (!stream) {
    await detectInputDevices();
    stream = await navigator.mediaDevices.getUserMedia({
      video: selectedDevices.videoId ? { deviceId: { exact: selectedDevices.videoId } } : { facingMode: "environment" },
      audio: selectedDevices.audioId ? { deviceId: { exact: selectedDevices.audioId } } : true,
    });
  }
  preview.srcObject = stream;
  preview.muted = true;
  preview.controls = false;
  preview.play();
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

async function startRecording() {
  try {
    await initStream();
    chunks = [];
    blob = null;
    chosenMimeType = pickMimeType();

    mediaRecorder = new MediaRecorder(stream, { mimeType: chosenMimeType });
    mediaRecorder.ondataavailable = (evt) => {
      if (evt.data && evt.data.size > 0) {
        chunks.push(evt.data);
      }
    };

    mediaRecorder.onstop = () => {
      blob = new Blob(chunks, { type: chosenMimeType.split(";")[0] });
      const url = URL.createObjectURL(blob);
      preview.srcObject = null;
      preview.src = url;
      preview.muted = false;
      preview.controls = true;

      startBtn.disabled = true;
      stopBtn.disabled = true;
      rerecordBtn.disabled = false;
      submitBtn.disabled = false;
      setStatus("Review your recording, then submit.");
    };

    mediaRecorder.start(200);
    startBtn.disabled = true;
    stopBtn.disabled = false;
    rerecordBtn.disabled = true;
    submitBtn.disabled = true;
    setStatus("Recording started...");
    startTimer();
  } catch (err) {
    console.error(err);
    setStatus("Could not access camera/microphone. Use HTTPS and grant permission.", true);
  }
}

function stopRecording() {
  if (mediaRecorder && mediaRecorder.state !== "inactive") {
    mediaRecorder.stop();
  }
  stopTimer();
  timerLabel.textContent = `${MAX_SECONDS.toFixed(1)}s remaining`;
}

async function resetRecorder() {
  stopTimer();
  if (preview.src && preview.srcObject == null) {
    URL.revokeObjectURL(preview.src);
  }
  await initStream();
  blob = null;
  startBtn.disabled = false;
  stopBtn.disabled = true;
  rerecordBtn.disabled = true;
  submitBtn.disabled = true;
  timerLabel.textContent = `${MAX_SECONDS.toFixed(1)}s remaining`;
  setStatus("Ready to record. Tap Record to initialize camera and microphone.");
}

function uploadRecording() {
  if (!blob) {
    setStatus("No recording to upload.", true);
    return;
  }

  const duration = Math.min(MAX_SECONDS, (Date.now() - startedAt) / 1000);
  const ext = blob.type.includes("mp4") ? "mp4" : "webm";
  const formData = new FormData();
  formData.append("video", blob, `guest-message.${ext}`);
  formData.append("duration_seconds", duration.toString());
  formData.append("guest_name", guestNameInput.value.trim());

  progressBar.hidden = false;
  progressBar.value = 0;
  submitBtn.disabled = true;

  const xhr = new XMLHttpRequest();
  xhr.open("POST", "/upload");

  xhr.upload.onprogress = (evt) => {
    if (evt.lengthComputable) {
      progressBar.value = (evt.loaded / evt.total) * 100;
    }
  };

  xhr.onload = () => {
    submitBtn.disabled = false;
    if (xhr.status >= 200 && xhr.status < 300) {
      progressBar.value = 100;
      setStatus("Uploaded successfully. Thank you!");
      rerecordBtn.disabled = false;
    } else {
      const detail = (() => {
        try { return JSON.parse(xhr.responseText).detail; } catch { return xhr.responseText; }
      })();
      setStatus(`Upload failed: ${detail}`, true);
    }
  };

  xhr.onerror = () => {
    submitBtn.disabled = false;
    setStatus("Upload failed due to network error.", true);
  };

  xhr.send(formData);
}

startBtn.addEventListener("click", startRecording);
stopBtn.addEventListener("click", stopRecording);
rerecordBtn.addEventListener("click", resetRecorder);
submitBtn.addEventListener("click", uploadRecording);

setStatus("Ready to record. Tap Record to initialize camera and microphone.");
