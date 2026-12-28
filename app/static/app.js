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

async function matchNearestPlace(selectId, newNameId = "fuel-new-place", assetKind = "auto", hintId = "nearest-hint") {
  if (!navigator.geolocation) return;
  const hint = document.getElementById(hintId);
  if (hint) hint.textContent = "Locating…";
  navigator.geolocation.getCurrentPosition(async (pos) => {
    try {
      const qs = new URLSearchParams({
        lat: String(pos.coords.latitude),
        lon: String(pos.coords.longitude),
        kind: assetKind || "auto",
        limit: "1",
      });
      const res = await fetch(`/api/nearest-place?${qs}`);
      const list = await res.json();
      const hit = list && list[0];
      const maxDist = assetKind === "plane" ? 10.0 : 2.0;
      if (hit && hit.distance_mi <= maxDist) {
        const sel = document.getElementById(selectId);
        const inp = document.getElementById(newNameId);
        if (hit.id) {
          if (sel) sel.value = String(hit.id);
          if (inp && !inp.dataset.ocrFilled) inp.value = "";
        } else if (inp && !inp.value) {
          inp.value = hit.name;
        }
        if (hint) hint.textContent = `📍 ${hit.name} (${hit.distance_mi} mi${hit.source === "osm" ? ", nearby" : ""})`;
      } else if (hint) {
        hint.textContent = "";
      }
    } catch (_) {
      if (hint) hint.textContent = "";
    }
  }, () => {
    if (hint) hint.textContent = "";
  }, { enableHighAccuracy: true, timeout: 6000 });
}
