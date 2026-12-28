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
  const hint = document.getElementById(hintId);
  if (!navigator.geolocation) {
    if (hint) hint.textContent = "Location unavailable — list is A–Z";
    return;
  }
  if (hint) hint.textContent = "Locating…";
  navigator.geolocation.getCurrentPosition(async (pos) => {
    try {
      const qs = new URLSearchParams({
        lat: String(pos.coords.latitude),
        lon: String(pos.coords.longitude),
        kind: assetKind || "auto",
        limit: "25",
      });
      const res = await fetch(`/api/nearest-place?${qs}`);
      const list = await res.json();
      const sel = document.getElementById(selectId);
      const inp = document.getElementById(newNameId);
      if (sel && Array.isArray(list) && list.length) {
        const prevVal = sel.value;
        sel.innerHTML = '<option value="">— Select or type new —</option>';
        for (const item of list) {
          const opt = document.createElement("option");
          opt.value = item.id ? String(item.id) : "";
          opt.dataset.name = item.name;
          opt.textContent = `${item.name} (${item.distance_mi} mi${item.source === "osm" ? " · new" : ""})`;
          sel.appendChild(opt);
        }
        if (prevVal && list.some((x) => String(x.id) === prevVal)) sel.value = prevVal;
      }
      const hit = list && list[0];
      const maxDist = assetKind === "plane" ? 10.0 : 2.0;
      if (hit && hit.distance_mi <= maxDist) {
        if (hit.id) {
          if (sel) sel.value = String(hit.id);
          if (inp && !inp.dataset.ocrFilled) inp.value = "";
        } else if (inp && !inp.value) {
          inp.value = hit.name;
        }
        if (hint) hint.textContent = `📍 ${hit.name} (${hit.distance_mi} mi${hit.source === "osm" ? ", nearby" : ""})`;
      } else if (hint) {
        hint.textContent = list.length ? `Sorted nearest first (${list[0].distance_mi} mi)` : "";
      }
    } catch (_) {
      if (hint) hint.textContent = "Lookup failed — list is A–Z";
    }
  }, (err) => {
    if (hint) hint.textContent = err && err.code === 1 ? "Location blocked — allow in browser for nearest" : "Location timeout — list is A–Z";
  }, { enableHighAccuracy: true, timeout: 6000 });
}
