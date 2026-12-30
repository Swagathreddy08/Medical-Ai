const API = "";
const SESSION_KEY = "mediguide_session";
let session = null;
try {
  session = JSON.parse(localStorage.getItem(SESSION_KEY) || "null");
} catch (_error) {
  localStorage.removeItem(SESSION_KEY);
}
if (!session || typeof session.token !== "string" || typeof session.patient_id !== "string") {
  session = null;
  localStorage.removeItem(SESSION_KEY);
}

const titleByView = {
  overview: "Overview",
  assist: "Symptom Assistant",
  profile: "Patient Profile",
  history: "Symptom History",
};

function showToast(message) {
  const toast = document.getElementById("toast");
  toast.textContent = message;
  toast.classList.add("show");
  window.setTimeout(() => toast.classList.remove("show"), 2600);
}

async function api(path, options = {}) {
  const headers = { "Content-Type": "application/json", ...(options.headers || {}) };
  if (session?.token) headers.Authorization = `Bearer ${session.token}`;
  const response = await fetch(API + path, {
    ...options,
    headers,
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const detail = typeof data.detail === "string" ? data.detail : "Request failed";
    const error = new Error(detail);
    error.status = response.status;
    throw error;
  }
  return data;
}

function escapeHtml(value) {
  const element = document.createElement("div");
  element.textContent = String(value ?? "");
  return element.innerHTML;
}

function setSession(data) {
  session = { token: data.token, patient_id: data.patient_id, patient: data.patient };
  localStorage.setItem(SESSION_KEY, JSON.stringify(session));
  applySession();
}

function applySession() {
  const loggedIn = Boolean(session?.token);
  document.getElementById("auth-screen").classList.toggle("hidden", loggedIn);
  document.querySelector(".shell").classList.toggle("authenticated", loggedIn);
  document.getElementById("assistant-launcher").classList.toggle("visible", loggedIn);

  if (!loggedIn) return;

  const patientId = session.patient_id;
  ["symptom-patient-id", "history-patient-id"].forEach((id) => {
    document.getElementById(id).value = patientId;
  });
  document.getElementById("account-name").textContent = session.patient?.name || "Patient";
  document.getElementById("account-phone").textContent = session.patient?.phone || "";
  document.getElementById("account-avatar").textContent =
    (session.patient?.name || "P").trim().charAt(0).toUpperCase();
  document.getElementById("welcome-name").textContent =
    `Good to see you, ${session.patient?.name || "Patient"}`;
  document.getElementById("profile-name").textContent = session.patient?.name || "Patient";
  document.getElementById("profile-phone").textContent = session.patient?.phone || "";
  document.getElementById("profile-avatar").textContent =
    (session.patient?.name || "P").trim().charAt(0).toUpperCase();
  document.getElementById("detail-name").textContent = session.patient?.name || "—";
  document.getElementById("detail-age").textContent = session.patient?.age ?? "—";
  document.getElementById("detail-phone").textContent = session.patient?.phone || "—";
  document.getElementById("detail-address").textContent = session.patient?.address || "—";
  document.getElementById("detail-patient-id").textContent = patientId;
}

async function signIn(form) {
  const payload = Object.fromEntries(new FormData(form));
  const data = await api("/auth/login", { method: "POST", body: JSON.stringify(payload) });
  setSession(data);
  form.reset();
  showToast("Welcome back");
}

async function register(form) {
  const payload = Object.fromEntries(new FormData(form));
  payload.age = Number(payload.age);
  const data = await api("/auth/register", { method: "POST", body: JSON.stringify(payload) });
  setSession(data);
  form.reset();
  showToast("Patient profile created");
}

document.querySelectorAll(".auth-tab").forEach((tab) => {
  tab.addEventListener("click", () => {
    document.querySelectorAll(".auth-tab").forEach((item) => item.classList.remove("active"));
    tab.classList.add("active");
    const loginMode = tab.dataset.authTab === "login";
    document.getElementById("login-form").hidden = !loginMode;
    document.getElementById("register-form").hidden = loginMode;
  });
});

document.getElementById("login-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  try {
    await signIn(event.currentTarget);
  } catch (error) {
    showToast(error.message);
  }
});

document.getElementById("register-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  try {
    await register(event.currentTarget);
  } catch (error) {
    showToast(error.message);
  }
});

document.getElementById("logout-button").addEventListener("click", async () => {
  let serverRevoked = true;
  try {
    await api("/auth/logout", { method: "POST" });
  } catch (_error) {
    serverRevoked = false;
  }
  localStorage.removeItem(SESSION_KEY);
  session = null;
  applySession();
  document.getElementById("assistant-panel").classList.remove("open");
  showToast(serverRevoked
    ? "Signed out"
    : "Signed out on this device; the server could not revoke the session");
});

const editProfileButton = document.getElementById("edit-profile-button");
const profileEditForm = document.getElementById("profile-edit-form");

function setProfileEditMode(editing) {
  profileEditForm.hidden = !editing;
  editProfileButton.hidden = editing;
  if (!editing || !session?.patient) return;

  profileEditForm.elements.name.value = session.patient.name || "";
  profileEditForm.elements.age.value = session.patient.age ?? "";
  profileEditForm.elements.phone.value = session.patient.phone || "";
  profileEditForm.elements.address.value = session.patient.address || "";
}

editProfileButton.addEventListener("click", () => setProfileEditMode(true));
document.getElementById("cancel-profile-edit").addEventListener("click", () => setProfileEditMode(false));

profileEditForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (!session?.patient_id) return;

  const submitButton = profileEditForm.querySelector('button[type="submit"]');
  submitButton.disabled = true;
  submitButton.textContent = "Saving...";

  const payload = Object.fromEntries(new FormData(profileEditForm));
  payload.age = Number(payload.age);

  try {
    await api(`/profile/${encodeURIComponent(session.patient_id)}`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    });
    session.patient = { ...session.patient, ...payload };
    localStorage.setItem(SESSION_KEY, JSON.stringify(session));
    applySession();
    setProfileEditMode(false);
    showToast("Profile updated");
  } catch (error) {
    showToast(error.message);
  } finally {
    submitButton.disabled = false;
    submitButton.textContent = "Save changes";
  }
});

const assistantLauncher = document.getElementById("assistant-launcher");
const assistantPanel = document.getElementById("assistant-panel");
assistantLauncher.addEventListener("click", () => assistantPanel.classList.toggle("open"));
document.getElementById("assistant-close").addEventListener("click", () => assistantPanel.classList.remove("open"));

document.getElementById("assistant-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const input = document.getElementById("assistant-input");
  const message = input.value.trim();
  if (!message) return;

  const messages = document.getElementById("assistant-messages");
  messages.insertAdjacentHTML("beforeend", `<div class="assistant-message user">${escapeHtml(message)}</div>`);
  input.value = "";
  messages.insertAdjacentHTML("beforeend", `<div class="assistant-message bot typing">MediGuide is thinking...</div>`);
  messages.scrollTop = messages.scrollHeight;

  try {
    const data = await api("/assistant/chat", { method: "POST", body: JSON.stringify({ message }) });
    messages.querySelector(".typing")?.remove();
    messages.insertAdjacentHTML("beforeend", `<div class="assistant-message bot">${escapeHtml(data.answer)}</div>`);
  } catch (error) {
    messages.querySelector(".typing")?.remove();
    messages.insertAdjacentHTML("beforeend", `<div class="assistant-message bot">${escapeHtml(error.message)}</div>`);
  }
  messages.scrollTop = messages.scrollHeight;
});

document.querySelectorAll(".nav-item").forEach((button) => {
  button.addEventListener("click", () => {
    openView(button.dataset.view);
  });
});

function openView(view) {
  document.querySelectorAll(".nav-item").forEach((item) => item.classList.remove("active"));
  document.querySelectorAll(".view").forEach((section) => section.classList.remove("active"));
  document.querySelector(`.nav-item[data-view="${view}"]`)?.classList.add("active");
  document.getElementById(`${view}-view`)?.classList.add("active");
  document.getElementById("page-title").textContent = titleByView[view] || "MediGuide";
  if (view === "overview") loadOverviewHistory();
}

document.querySelectorAll("[data-open-view]").forEach((button) => {
  button.addEventListener("click", () => openView(button.dataset.openView));
});

document.getElementById("symptom-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const button = document.getElementById("submit-symptoms");
  button.disabled = true;
  button.innerHTML = "Analyzing <span>•••</span>";

  const payload = {
    patient_id: document.getElementById("symptom-patient-id").value.trim(),
    symtoms: document.getElementById("symptoms").value.trim(),
    duration: document.getElementById("duration").value.trim(),
    location: document.getElementById("symptom-location").value.trim(),
  };

  try {
    let data;
    try {
      const queued = await api("/symptoms/queue", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      for (let attempt = 0; attempt < 60; attempt += 1) {
        await new Promise((resolve) => window.setTimeout(resolve, 1000));
        const polled = await api(`/symptoms/jobs/${encodeURIComponent(queued.job_id)}`);
        if (polled.status === "completed") {
          data = polled.result;
          break;
        }
        if (polled.status === "failed") {
          throw new Error(polled.result?.detail || "Symptom assessment failed");
        }
      }
    } catch (error) {
      if (error.message !== "Redis queue is unavailable" &&
          error.message !== "Could not queue symptom assessment") {
        throw error;
      }
      data = await api("/symptoms/submit", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      showToast("Redis is unavailable; completed assessment directly");
    }
    if (!data) throw new Error("The assessment is still processing. Please try again shortly.");
    const classification = data.classification;
    const emergency = data.emergency;
    let doctorResults = [];
    let doctorSearchError = "";
    if (classification.is_medical) {
      try {
        const search = await api(
          `/symptoms/${encodeURIComponent(data.symptom_id)}/doctors`,
          {
            method: "POST",
            body: JSON.stringify({ location: payload.location }),
          },
        );
        doctorResults = search.doctors;
      } catch (error) {
        doctorSearchError = error.message;
      }
    }
    const doctorCards = doctorResults.length
      ? `<div class="doctor-list">${doctorResults.map((doctor) => `
          <div class="doctor">
            <strong>${escapeHtml(doctor.name)}</strong>
            <p>${escapeHtml(doctor.address)}</p>
            <a href="${escapeHtml(doctor.maps_url)}" target="_blank" rel="noopener noreferrer">
              Open in Google Maps
            </a>
          </div>`).join("")}</div>`
      : doctorSearchError
        ? `<p>Google Places search is unavailable: ${escapeHtml(doctorSearchError)}</p>`
        : `<p>No doctor listings were found near ${escapeHtml(payload.location)}.</p>`;
    const doctorSection = classification.is_medical
      ? `<div><strong>Nearby doctor listings</strong><small class="google-attribution">Google Maps</small>${doctorCards}</div>`
      : "";

    document.getElementById("empty-state").hidden = true;
    document.getElementById("result").hidden = false;
    document.getElementById("result").innerHTML = `
      <div class="classification">
        <div class="urgency ${classification.is_emergency ? "emergency" : ""}">
          <strong>${classification.is_emergency ? "Emergency assessment" : "Assessment complete"}</strong>
          ${escapeHtml(emergency?.alert || "This information is for guidance and is not a diagnosis.")}
        </div>
        <div class="classification-grid">
          <div class="metric"><span>Category</span><strong>${escapeHtml(classification.category)}</strong></div>
          <div class="metric"><span>Urgency</span><strong>${escapeHtml(classification.urgency)}</strong></div>
          <div class="metric"><span>Specialty</span><strong>${escapeHtml(classification.specialty)}</strong></div>
          <div class="metric"><span>Medical</span><strong>${classification.is_medical ? "Yes" : "No"}</strong></div>
        </div>
        ${classification.missing_information?.length
          ? `<div><strong>More information</strong><p>${classification.missing_information.map(escapeHtml).join("<br>")}</p></div>`
          : ""}
        ${doctorSection}
      </div>`;
  } catch (error) {
    showToast(error.message);
  } finally {
    button.disabled = false;
    button.innerHTML = "Analyze symptoms <span>→</span>";
  }
});

document.getElementById("history-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const patientId = document.getElementById("history-patient-id").value.trim();
  try {
    const data = await api(`/retrieve?patient_id=${encodeURIComponent(patientId)}`);
    if (data.total_records === 0) {
      document.getElementById("history-output").innerHTML =
        '<div class="result-panel overview-empty">No symptom assessments recorded yet.</div>';
      return;
    }
    document.getElementById("history-output").innerHTML = data.symptoms_history.map((record) => `
      <article class="history-item">
        <strong>${escapeHtml(record.symtoms)}</strong>
        <p>Duration: ${escapeHtml(record.duration)} · ${escapeHtml(record.urgency || "routine")}</p>
        <p>Classification: ${escapeHtml(record.classification || "unknown")} · Specialty: ${escapeHtml(record.suggested_specialty || "General Medicine")}</p>
      </article>`).join("");
  } catch (error) {
    document.getElementById("history-output").innerHTML =
      `<div class="result-panel">${escapeHtml(error.message)}</div>`;
  }
});

applySession();
loadOverviewHistory();

async function loadOverviewHistory() {
  if (!session?.token || !session.patient_id) return;
  try {
    const data = await api(`/retrieve?patient_id=${encodeURIComponent(session.patient_id)}`);
    const records = data.symptoms_history.slice(0, 3);
    document.getElementById("history-summary").textContent =
      `${data.total_records} assessment${data.total_records === 1 ? "" : "s"} recorded`;
    document.getElementById("overview-history").innerHTML = records.map((record) => `
      <article class="overview-record">
        <span class="record-dot ${record.is_emergency ? "emergency" : ""}"></span>
        <div>
          <strong>${escapeHtml(record.symtoms)}</strong>
          <small>${escapeHtml(record.duration)} · ${escapeHtml(record.urgency || "routine")}</small>
        </div>
        <b>${escapeHtml(record.classification || "assessment")}</b>
      </article>`).join("");
  } catch (_error) {
    document.getElementById("overview-history").innerHTML =
      '<div class="overview-empty">No recent assessments yet.</div>';
  }
}

async function verifySession() {
  if (!session?.token) return;
  try {
    const data = await api("/auth/me");
    session.patient = data.patient;
    localStorage.setItem(SESSION_KEY, JSON.stringify(session));
    applySession();
  } catch (_error) {
    localStorage.removeItem(SESSION_KEY);
    session = null;
    applySession();
  }
}

verifySession();
