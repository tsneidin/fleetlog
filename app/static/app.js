if ("serviceWorker" in navigator) {
  navigator.serviceWorker.register("/static/sw.js").catch(() => {});
}

async function compressImage(file, maxDim = 1600, quality = 0.82) {
  if (!file || !file.type.startsWith("image/")) return file;
  return new Promise((resolve) => {
    const img = new Image();
    img.onload = () => {
      let { width, height } = img;
      if (width > maxDim || height > maxDim) {
        const scale = maxDim / Math.max(width, height);
        width = Math.round(width * scale);
        height = Math.round(height * scale);
      }
      const canvas = document.createElement("canvas");
      canvas.width = width;
      canvas.height = height;
      canvas.getContext("2d").drawImage(img, 0, 0, width, height);
      canvas.toBlob((blob) => {
        if (!blob) return resolve(file);
        resolve(new File([blob], file.name.replace(/\.\w+$/, ".jpg"), { type: "image/jpeg" }));
      }, "image/jpeg", quality);
    };
    img.onerror = () => resolve(file);
    img.src = URL.createObjectURL(file);
  });
}

async function quickSnapUpload(input) {
  const file = input.files?.[0];
  if (!file) return;
  const compressed = await compressImage(file);
  const fd = new FormData();
  fd.append("file", compressed);
  const btn = document.getElementById("fab-camera");
  if (btn) btn.textContent = "…";
  try {
    const res = await fetch("/api/inbox", { method: "POST", body: fd });
    const data = await res.json();
    if (res.ok && data.id) {
      window.location.href = `/log?inbox_id=${data.id}`;
    } else {
      alert(data.detail || "Upload failed");
    }
  } catch (err) {
    alert("Upload error: " + err.message);
  } finally {
    if (btn) btn.textContent = "📷";
    input.value = "";
  }
}

async function matchNearestPlace(selectId) {
  if (!navigator.geolocation) return;
  navigator.geolocation.getCurrentPosition(async (pos) => {
    try {
      const res = await fetch(`/api/nearest-place?lat=${pos.coords.latitude}&lon=${pos.coords.longitude}&limit=1`);
      const list = await res.json();
      if (list && list[0] && list[0].distance_mi < 1.5) {
        const el = document.getElementById(selectId);
        if (el) el.value = String(list[0].id);
      }
    } catch (_) {}
  }, () => {}, { timeout: 4000 });
}
