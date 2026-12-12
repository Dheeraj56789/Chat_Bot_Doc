import { ApiError, apiFetch, streamChat, uploadFilesWithProgress } from "./api.js";
import { el, renderSafeMarkdown } from "./markdown.js";

const state = {
  user: null,
  workspaces: [],
  activeWorkspaceId: null,
  documents: [],
  selectedDocumentIds: [],
  conversations: [],
  activeConversationId: null,
  activeMessages: [],
  activeCitations: [],
  analytics: null,
  previewData: null,
  previewHighlightLocator: null,
  route: window.location.pathname || "/",
  theme: localStorage.getItem("documind_theme") || "light",
  sourcesCollapsed: false,
  mobileSidebarOpen: false,
  mobileSourcesOpen: false,
  isStreaming: false,
  abortController: null,
  taskMode: "qa",
  retrievalPrefs: {
    top_k: 6,
    use_hybrid: true,
    use_reranker: false,
  },
  pollTimer: null,
};

function applyTheme(theme) {
  state.theme = theme === "dark" ? "dark" : "light";
  document.documentElement.setAttribute("data-theme", state.theme);
  localStorage.setItem("documind_theme", state.theme);
}

function showToast(message, type = "info") {
  const container = document.getElementById("toast-container");
  const t = el("div", { class: `toast ${type}`, text: message });
  container.appendChild(t);
  setTimeout(() => t.remove(), 4200);
}

function closeModal() {
  document.getElementById("modal-backdrop").classList.add("hidden");
}

function openModal(title, bodyNode, footerNodes = []) {
  document.getElementById("modal-title").textContent = title;
  const body = document.getElementById("modal-body");
  body.replaceChildren(bodyNode);
  const footer = document.getElementById("modal-footer");
  footer.replaceChildren(...footerNodes);
  document.getElementById("modal-backdrop").classList.remove("hidden");
}

document.getElementById("modal-close-btn").addEventListener("click", closeModal);
document.getElementById("modal-backdrop").addEventListener("click", (e) => {
  if (e.target.id === "modal-backdrop") closeModal();
});

function navigate(path) {
  if (state.route !== path) {
    window.history.pushState({}, "", path);
    state.route = path;
  }
  state.mobileSidebarOpen = false;
  render();
}

window.addEventListener("popstate", () => {
  state.route = window.location.pathname || "/";
  render();
});

function statusBadge(status) {
  const s = String(status || "").toUpperCase();
  if (s === "READY") return el("span", { class: "badge badge-ready", text: "READY" });
  if (s === "FAILED") return el("span", { class: "badge badge-failed", text: "FAILED" });
  return el("span", { class: "badge badge-processing", text: s });
}

function formatBytes(bytes) {
  if (!bytes) return "0 B";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1048576) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / 1048576).toFixed(2)} MB`;
}

function formatDate(iso) {
  if (!iso) return "-";
  try {
    return new Date(iso).toLocaleString();
  } catch {
    return iso;
  }
}

async function bootstrapSession() {
  try {
    state.user = await apiFetch("/api/v1/auth/me");
    await loadWorkspaceData();
  } catch {
    state.user = null;
  }
}

async function loadWorkspaceData() {
  if (!state.user) return;
  const wsRes = await apiFetch("/api/v1/workspaces?page=1&page_size=50");
  state.workspaces = wsRes.items || [];
  if (
    !state.activeWorkspaceId ||
    !state.workspaces.some((w) => w.id === state.activeWorkspaceId)
  ) {
    state.activeWorkspaceId = state.workspaces[0]?.id || null;
  }
  await Promise.all([loadDocuments(), loadConversations()]);
}

async function loadDocuments() {
  if (!state.user || !state.activeWorkspaceId) {
    state.documents = [];
    return;
  }
  const res = await apiFetch(
    `/api/v1/documents?workspace_id=${encodeURIComponent(state.activeWorkspaceId)}&page=1&page_size=100`
  );
  state.documents = res.items || [];
  const validIds = new Set(state.documents.map((d) => d.id));
  state.selectedDocumentIds = state.selectedDocumentIds.filter((id) => validIds.has(id));
  manageIngestionPolling();
}

async function loadConversations() {
  if (!state.user || !state.activeWorkspaceId) {
    state.conversations = [];
    return;
  }
  const res = await apiFetch(
    `/api/v1/conversations?workspace_id=${encodeURIComponent(state.activeWorkspaceId)}&page=1&page_size=50`
  );
  state.conversations = res.items || [];
}

function manageIngestionPolling() {
  const hasActiveJobs = state.documents.some((d) =>
    ["UPLOADED", "QUEUED", "PROCESSING", "INDEXING"].includes(d.status)
  );
  if (hasActiveJobs && !state.pollTimer) {
    state.pollTimer = setInterval(async () => {
      try {
        await loadDocuments();
        if (
          ["/app/documents", "/app/upload", "/app/dashboard", "/app/chat"].includes(
            state.route
          )
        ) {
          render();
        }
      } catch {
        // ignore transient poll error
      }
    }, 3000);
  } else if (!hasActiveJobs && state.pollTimer) {
    clearInterval(state.pollTimer);
    state.pollTimer = null;
  }
}

async function openConversation(conversationId) {
  try {
    const detail = await apiFetch(`/api/v1/conversations/${encodeURIComponent(conversationId)}`);
    state.activeConversationId = detail.id;
    state.activeMessages = detail.messages || [];
    state.selectedDocumentIds = detail.selected_document_ids || [];
    const lastWithCits = [...state.activeMessages]
      .reverse()
      .find((m) => m.role === "assistant" && m.source_citations?.length);
    state.activeCitations = lastWithCits ? lastWithCits.source_citations : [];
    navigate("/app/chat");
  } catch (err) {
    showToast(err.message || "Failed to load conversation", "error");
  }
}

async function openDocumentPreview(documentId, highlightCitation = null) {
  try {
    const params = new URLSearchParams({ limit: "60" });
    if (highlightCitation?.page_number) {
      params.set("page", String(highlightCitation.page_number));
    }
    const preview = await apiFetch(
      `/api/v1/documents/${encodeURIComponent(documentId)}/preview?${params.toString()}`
    );
    state.previewData = preview;
    state.previewHighlightLocator = highlightCitation?.source_locator || null;

    if (highlightCitation) {
      // Open modal immediately for fast source inspection from chat
      const container = el("div", { style: "display:flex;flex-direction:column;gap:12px;" });
      container.appendChild(
        el("div", { class: "badge badge-accent", text: `Source: ${highlightCitation.source_locator}` })
      );
      if (!preview.chunks.length) {
        container.appendChild(el("p", { text: "No extracted chunks found for this location." }));
      } else {
        for (const ch of preview.chunks) {
          const isMatch =
            highlightCitation.chunk_index === ch.chunk_index ||
            highlightCitation.source_locator === ch.source_locator;
          container.appendChild(
            el(
              "div",
              {
                class: "card",
                style: isMatch ? "border-color: var(--accent-primary); background: var(--accent-soft);" : "",
              },
              [
                el("div", {
                  class: "doc-meta",
                  text: `Chunk #${ch.chunk_index + 1} · ${ch.source_locator}`,
                }),
                el("p", { style: "margin:8px 0 0; white-space:pre-wrap; font-size:0.88rem;", text: ch.content }),
              ]
            )
          );
        }
      }
      openModal(preview.document.original_filename, container, [
        el("button", {
          type: "button",
          class: "btn btn-secondary",
          text: "Open Full Preview Page",
          onClick: () => {
            closeModal();
            navigate(`/app/preview/${documentId}`);
          },
        }),
        el("button", {
          type: "button",
          class: "btn btn-primary",
          text: "Close",
          onClick: closeModal,
        }),
      ]);
    } else {
      navigate(`/app/preview/${documentId}`);
    }
  } catch (err) {
    showToast(err.message || "Unable to preview document", "error");
  }
}

async function logoutUser() {
  try {
    await apiFetch("/api/v1/auth/logout", { method: "POST" });
  } catch {
    // ignore
  }
  state.user = null;
  state.workspaces = [];
  state.documents = [];
  state.conversations = [];
  state.activeConversationId = null;
  state.activeMessages = [];
  if (state.pollTimer) {
    clearInterval(state.pollTimer);
    state.pollTimer = null;
  }
  navigate("/login");
}

/* ---------------- VIEWS ---------------- */

function renderLandingView() {
  const nav = el("header", { class: "landing-nav" }, [
    el("div", { class: "brand-mark" }, [
      el("div", { class: "brand-icon", text: "D" }),
      el("span", { text: "DocuMind" }),
    ]),
    el("div", { style: "display:flex;gap:10px;align-items:center;" }, [
      el("button", {
        type: "button",
        class: "icon-btn",
        title: "Toggle theme",
        text: state.theme === "dark" ? "☀" : "🌙",
        onClick: () => {
          applyTheme(state.theme === "dark" ? "light" : "dark");
          render();
        },
      }),
      state.user
        ? el("button", {
            type: "button",
            class: "btn btn-primary",
            text: "Open Workspace",
            onClick: () => navigate("/app/chat"),
          })
        : el("div", { style: "display:flex;gap:8px;" }, [
            el("button", {
              type: "button",
              class: "btn btn-secondary",
              text: "Sign In",
              onClick: () => navigate("/login"),
            }),
            el("button", {
              type: "button",
              class: "btn btn-primary",
              text: "Get Started",
              onClick: () => navigate("/register"),
            }),
          ]),
    ]),
  ]);

  const hero = el("section", { class: "landing-hero" }, [
    el("div", { class: "landing-hero-inner" }, [
      el("span", { class: "hero-pill", text: "Enterprise-Grade Multi-Document RAG" }),
      el("h1", { text: "Turn Your Documents Into Verifiable Answers" }),
      el("p", {
        text: "Upload PDFs, Word documents, Markdown, and text files into isolated workspaces. DocuMind indexes your knowledge with Gemini embeddings, ChromaDB vector search, hybrid BM25 retrieval, and grounded SSE streaming with clickable citations.",
      }),
      el("div", { class: "hero-actions" }, [
        el("button", {
          type: "button",
          class: "btn btn-primary",
          text: state.user ? "Launch AI Chat" : "Create Free Account",
          onClick: () => navigate(state.user ? "/app/chat" : "/register"),
        }),
        el("button", {
          type: "button",
          class: "btn btn-secondary",
          text: "Explore API Docs",
          onClick: () => window.open("/api/docs", "_blank", "noopener"),
        }),
      ]),
    ]),
  ]);

  const features = [
    ["Genuine RAG Grounding", "Strict retrieval thresholds prevent hallucinated answers when evidence is missing."],
    ["Hybrid + MMR Retrieval", "Combines ChromaDB dense vector search, BM25 keyword matching, RRF, and optional reranking."],
    ["Verifiable Citations", "Every answer cites exact filenames, pages, and sections with one-click source preview."],
    ["Multi-Tenant Isolation", "Argon2id passwords, HTTP-only JWT cookies, CSRF protection, and strict per-user vector filtering."],
  ];

  const grid = el(
    "section",
    { class: "features-grid" },
    features.map(([title, desc]) =>
      el("div", { class: "feature-card" }, [
        el("h3", { text: title }),
        el("p", { text: desc }),
      ])
    )
  );

  return el("div", { class: "landing-shell" }, [nav, hero, grid]);
}

function renderAuthView(mode) {
  const isRegister = mode === "register";
  const errorBox = el("div", { class: "form-error hidden" });
  const nameInput = isRegister
    ? el("input", { class: "form-input", type: "text", required: true, placeholder: "Alex Morgan" })
    : null;
  const emailInput = el("input", {
    class: "form-input",
    type: "email",
    required: true,
    placeholder: "you@company.com",
  });
  const passwordInput = el("input", {
    class: "form-input",
    type: "password",
    required: true,
    minlength: isRegister ? "8" : "1",
    placeholder: isRegister ? "Minimum 8 characters" : "Enter password",
  });
  const submitBtn = el("button", {
    type: "submit",
    class: "btn btn-primary",
    style: "width:100%;margin-top:6px;",
    text: isRegister ? "Create Account" : "Sign In",
  });

  const form = el("form", {
    onSubmit: async (e) => {
      e.preventDefault();
      errorBox.classList.add("hidden");
      submitBtn.disabled = true;
      try {
        if (isRegister) {
          await apiFetch("/api/v1/auth/register", {
            method: "POST",
            body: JSON.stringify({
              full_name: nameInput.value.trim(),
              email: emailInput.value.trim(),
              password: passwordInput.value,
            }),
          });
        }
        const session = await apiFetch("/api/v1/auth/login", {
          method: "POST",
          body: JSON.stringify({
            email: emailInput.value.trim(),
            password: passwordInput.value,
          }),
        });
        state.user = session.user;
        await loadWorkspaceData();
        showToast(isRegister ? "Welcome to DocuMind!" : "Signed in successfully.", "success");
        navigate("/app/dashboard");
      } catch (err) {
        errorBox.textContent = err.message || "Authentication failed.";
        errorBox.classList.remove("hidden");
      } finally {
        submitBtn.disabled = false;
      }
    },
  });

  if (isRegister) {
    form.appendChild(
      el("div", { class: "form-group" }, [
        el("label", { class: "form-label", text: "Full Name" }),
        nameInput,
      ])
    );
  }
  form.appendChild(
    el("div", { class: "form-group" }, [
      el("label", { class: "form-label", text: "Work Email" }),
      emailInput,
    ])
  );
  form.appendChild(
    el("div", { class: "form-group" }, [
      el("label", { class: "form-label", text: "Password" }),
      passwordInput,
    ])
  );
  form.appendChild(submitBtn);

  const card = el("div", { class: "auth-card" }, [
    el("div", { class: "brand-mark", style: "cursor:pointer;", onClick: () => navigate("/") }, [
      el("div", { class: "brand-icon", text: "D" }),
      el("span", { text: "DocuMind" }),
    ]),
    el("h2", { text: isRegister ? "Create your account" : "Welcome back" }),
    el("p", {
      class: "auth-subtitle",
      text: isRegister
        ? "Start organizing and chatting with your documents securely."
        : "Sign in to access your private document workspaces.",
    }),
    errorBox,
    form,
    el("p", { style: "margin-top:18px;font-size:0.86rem;text-align:center;color:var(--text-muted);" }, [
      isRegister ? "Already have an account? " : "Need an account? ",
      el("a", {
        href: isRegister ? "/login" : "/register",
        text: isRegister ? "Sign In" : "Register",
        onClick: (e) => {
          e.preventDefault();
          navigate(isRegister ? "/login" : "/register");
        },
      }),
    ]),
  ]);

  return el("div", { class: "auth-page" }, card);
}

function renderSidebar() {
  const navItems = [
    ["/app/dashboard", "Dashboard"],
    ["/app/chat", "AI Chat"],
    ["/app/documents", "Document Library"],
    ["/app/upload", "Upload Documents"],
    ["/app/workspaces", "Workspaces"],
    ["/app/history", "Chat History"],
    ["/app/analytics", "Analytics"],
    ["/app/profile", "Profile"],
    ["/app/settings", "Settings"],
  ];

  const wsSelect = el("select", {
    class: "sidebar-select",
    "aria-label": "Active Workspace",
    onChange: async (e) => {
      if (state.isStreaming) state.abortController?.abort();
      state.activeWorkspaceId = e.target.value;
      state.activeConversationId = null;
      state.activeMessages = [];
      state.activeCitations = [];
      state.selectedDocumentIds = [];
      await loadWorkspaceData();
      render();
    },
  });
  for (const ws of state.workspaces) {
    const opt = el("option", { value: ws.id, text: ws.name });
    if (ws.id === state.activeWorkspaceId) opt.selected = true;
    wsSelect.appendChild(opt);
  }

  const readyDocs = state.documents.filter((d) => d.status === "READY");
  const docChecklist = el("div", { class: "sidebar-doc-list" });
  if (!readyDocs.length) {
    docChecklist.appendChild(
      el("div", { style: "font-size:0.78rem;color:#94a3b8;padding:4px 6px;", text: "No READY documents yet" })
    );
  } else {
    for (const doc of readyDocs) {
      const checked = state.selectedDocumentIds.includes(doc.id);
      const cb = el("input", {
        type: "checkbox",
        checked: checked,
        onChange: () => {
          if (cb.checked) {
            state.selectedDocumentIds = [...state.selectedDocumentIds, doc.id];
          } else {
            state.selectedDocumentIds = state.selectedDocumentIds.filter((id) => id !== doc.id);
          }
          render();
        },
      });
      docChecklist.appendChild(
        el("label", { class: "sidebar-doc-item", title: doc.original_filename }, [
          cb,
          el("span", { text: doc.original_filename }),
        ])
      );
    }
  }

  const recentConvs = el("div", { class: "sidebar-conv-list" });
  for (const conv of state.conversations.slice(0, 8)) {
    const isActive = conv.id === state.activeConversationId;
    recentConvs.appendChild(
      el("button", {
        type: "button",
        class: `nav-item ${isActive ? "active" : ""}`,
        style: "padding:6px 8px;font-size:0.8rem;",
        text: conv.title,
        title: conv.title,
        onClick: () => openConversation(conv.id),
      })
    );
  }

  return el("aside", { class: `sidebar ${state.mobileSidebarOpen ? "open" : ""}` }, [
    el("div", { class: "brand-mark", style: "cursor:pointer;", onClick: () => navigate("/app/dashboard") }, [
      el("div", { class: "brand-icon", text: "D" }),
      el("span", { text: "DocuMind" }),
    ]),
    el("button", {
      type: "button",
      class: "btn btn-primary",
      style: "width:100%;",
      text: "+ New Chat",
      onClick: () => {
        if (state.isStreaming) state.abortController?.abort();
        state.activeConversationId = null;
        state.activeMessages = [];
        state.activeCitations = [];
        navigate("/app/chat");
      },
    }),
    el(
      "nav",
      { class: "sidebar-nav", "aria-label": "Main navigation" },
      navItems.map(([path, label]) =>
        el("button", {
          type: "button",
          class: `nav-item ${state.route === path ? "active" : ""}`,
          text: label,
          onClick: () => navigate(path),
        })
      )
    ),
    el("div", { class: "sidebar-section" }, [
      el("div", { class: "sidebar-label", text: "Workspace" }),
      wsSelect,
    ]),
    el("div", { class: "sidebar-section" }, [
      el("div", { class: "sidebar-label", text: `Chat Scope (${state.selectedDocumentIds.length || "All"} docs)` }),
      docChecklist,
    ]),
    el("div", { class: "sidebar-section" }, [
      el("div", { class: "sidebar-label", text: "Recent Chats" }),
      recentConvs,
    ]),
    el("div", { class: "sidebar-footer" }, [
      el("div", { style: "font-size:0.8rem;color:#cbd5e1;padding:0 6px;", text: state.user?.email || "" }),
      el("button", {
        type: "button",
        class: "nav-item",
        text: "Sign Out",
        onClick: logoutUser,
      }),
    ]),
  ]);
}

function renderTopbar(titleText) {
  const activeWs = state.workspaces.find((w) => w.id === state.activeWorkspaceId);
  return el("header", { class: "topbar" }, [
    el("div", { class: "topbar-left" }, [
      el("button", {
        type: "button",
        class: "icon-btn mobile-menu-btn",
        text: "☰",
        "aria-label": "Toggle menu",
        onClick: () => {
          state.mobileSidebarOpen = !state.mobileSidebarOpen;
          render();
        },
      }),
      el("h2", { class: "topbar-title", text: titleText }),
      activeWs ? el("span", { class: "badge badge-accent", text: activeWs.name }) : null,
    ]),
    el("div", { class: "topbar-actions" }, [
      el("button", {
        type: "button",
        class: "icon-btn",
        title: "Toggle Dark/Light Theme",
        text: state.theme === "dark" ? "☀" : "🌙",
        onClick: () => {
          applyTheme(state.theme === "dark" ? "light" : "dark");
          render();
        },
      }),
      el("button", {
        type: "button",
        class: "btn btn-secondary btn-sm",
        text: "Upload",
        onClick: () => navigate("/app/upload"),
      }),
    ]),
  ]);
}

function renderDashboardPage() {
  const readyCount = state.documents.filter((d) => d.status === "READY").length;
  const procCount = state.documents.filter((d) =>
    ["UPLOADED", "QUEUED", "PROCESSING", "INDEXING"].includes(d.status)
  ).length;
  const totalChunks = state.documents.reduce((acc, d) => acc + (d.chunk_count || 0), 0);

  const body = el("div", { class: "page-body" }, [
    el("div", { class: "page-header" }, [
      el("div", {}, [
        el("h1", { text: `Welcome, ${state.user?.full_name || "User"}` }),
        el("p", { text: "Manage your knowledge workspaces, upload documents, and ask grounded questions." }),
      ]),
      el("div", { style: "display:flex;gap:10px;" }, [
        el("button", { type: "button", class: "btn btn-secondary", text: "Upload Documents", onClick: () => navigate("/app/upload") }),
        el("button", { type: "button", class: "btn btn-primary", text: "Open AI Chat", onClick: () => navigate("/app/chat") }),
      ]),
    ]),
    el("div", { class: "stats-grid" }, [
      el("div", { class: "stat-card" }, [
        el("div", { class: "stat-label", text: "Workspaces" }),
        el("div", { class: "stat-value", text: String(state.workspaces.length) }),
      ]),
      el("div", { class: "stat-card" }, [
        el("div", { class: "stat-label", text: "Workspace Documents" }),
        el("div", { class: "stat-value", text: String(state.documents.length) }),
      ]),
      el("div", { class: "stat-card" }, [
        el("div", { class: "stat-label", text: "Indexed & Ready" }),
        el("div", { class: "stat-value", text: String(readyCount) }),
      ]),
      el("div", { class: "stat-card" }, [
        el("div", { class: "stat-label", text: "Processing" }),
        el("div", { class: "stat-value", text: String(procCount) }),
      ]),
      el("div", { class: "stat-card" }, [
        el("div", { class: "stat-label", text: "Indexed Chunks" }),
        el("div", { class: "stat-value", text: String(totalChunks) }),
      ]),
    ]),
    el("div", { class: "card" }, [
      el("h3", { style: "margin-top:0;", text: "Recent Workspace Documents" }),
      state.documents.length
        ? el(
            "div",
            { class: "docs-grid" },
            state.documents.slice(0, 6).map((doc) => renderDocumentCard(doc))
          )
        : el("p", {
            style: "color:var(--text-muted);",
            text: "No documents in this workspace yet. Upload a PDF, DOCX, TXT, or MD file to get started.",
          }),
    ]),
  ]);

  return body;
}

function renderDocumentCard(doc) {
  return el("article", { class: "doc-card" }, [
    el("div", { class: "doc-card-head" }, [
      el("div", { class: "doc-title", text: doc.original_filename }),
      statusBadge(doc.status),
    ]),
    el("div", { class: "doc-meta" }, [
      el("span", { text: doc.file_extension.toUpperCase() }),
      el("span", { text: formatBytes(doc.file_size_bytes) }),
      doc.page_count ? el("span", { text: `${doc.page_count} pages` }) : null,
      el("span", { text: `${doc.chunk_count} chunks` }),
    ]),
    ["UPLOADED", "QUEUED", "PROCESSING", "INDEXING"].includes(doc.status)
      ? el("div", { class: "progress-bar" }, [
          el("div", { class: "progress-fill", style: `width:${doc.progress_percent || 10}%` }),
        ])
      : null,
    doc.error_message
      ? el("div", { style: "color:var(--danger);font-size:0.8rem;", text: doc.error_message })
      : null,
    doc.preview_excerpt
      ? el("div", { class: "doc-excerpt", text: doc.preview_excerpt })
      : null,
    el("div", { class: "doc-actions" }, [
      doc.status === "READY"
        ? el("button", {
            type: "button",
            class: "btn btn-secondary btn-sm",
            text: "Preview",
            onClick: () => openDocumentPreview(doc.id),
          })
        : null,
      doc.status === "READY"
        ? el("button", {
            type: "button",
            class: "btn btn-secondary btn-sm",
            text: "Chat",
            onClick: () => {
              state.selectedDocumentIds = [doc.id];
              state.activeConversationId = null;
              state.activeMessages = [];
              navigate("/app/chat");
            },
          })
        : null,
      el("button", {
        type: "button",
        class: "btn btn-ghost btn-sm",
        text: "Reindex",
        onClick: async () => {
          try {
            await apiFetch(`/api/v1/documents/${doc.id}/reindex`, { method: "POST" });
            showToast("Document queued for reindexing.", "success");
            await loadDocuments();
            render();
          } catch (err) {
            showToast(err.message || "Reindex failed", "error");
          }
        },
      }),
      el("button", {
        type: "button",
        class: "btn btn-ghost btn-sm",
        style: "color:var(--danger);",
        text: "Delete",
        onClick: async () => {
          if (!confirm(`Delete "${doc.original_filename}" and all its vector chunks?`)) return;
          try {
            await apiFetch(`/api/v1/documents/${doc.id}`, { method: "DELETE" });
            showToast("Document deleted.", "success");
            await loadDocuments();
            render();
          } catch (err) {
            showToast(err.message || "Delete failed", "error");
          }
        },
      }),
    ]),
  ]);
}

function renderDocumentLibraryPage() {
  const searchInput = el("input", {
    class: "form-input",
    style: "max-width:300px;",
    placeholder: "Search documents by filename...",
  });
  const grid = el("div", { class: "docs-grid" });

  const renderFiltered = () => {
    const q = searchInput.value.trim().toLowerCase();
    const list = q
      ? state.documents.filter((d) => d.original_filename.toLowerCase().includes(q))
      : state.documents;
    grid.replaceChildren(
      ...(list.length
        ? list.map((d) => renderDocumentCard(d))
        : [el("p", { style: "color:var(--text-muted);", text: "No matching documents found." })])
    );
  };

  searchInput.addEventListener("input", renderFiltered);
  renderFiltered();

  return el("div", { class: "page-body" }, [
    el("div", { class: "page-header" }, [
      el("div", {}, [
        el("h1", { text: "Document Library" }),
        el("p", { text: "Browse, search, preview, reindex, or remove workspace documents." }),
      ]),
      el("div", { style: "display:flex;gap:10px;align-items:center;" }, [
        searchInput,
        el("button", {
          type: "button",
          class: "btn btn-primary",
          text: "Upload New",
          onClick: () => navigate("/app/upload"),
        }),
      ]),
    ]),
    grid,
  ]);
}

function renderUploadPage() {
  const fileInput = el("input", {
    type: "file",
    multiple: true,
    accept: ".pdf,.docx,.txt,.md",
    class: "hidden",
  });
  const progressWrap = el("div", { class: "card hidden", style: "margin-top:18px;" });
  const progressLabel = el("div", { style: "font-size:0.88rem;font-weight:600;margin-bottom:8px;" });
  const progressFill = el("div", { class: "progress-fill", style: "width:0%" });
  progressWrap.appendChild(progressLabel);
  progressWrap.appendChild(el("div", { class: "progress-bar" }, progressFill));

  const dropzone = el("div", { class: "dropzone", tabindex: "0" }, [
    el("h3", { style: "margin:0 0 8px;", text: "Drag & Drop Documents Here" }),
    el("p", {
      style: "margin:0 0 16px;color:var(--text-muted);",
      text: "Supports PDF (including scanned PDFs via OCR), DOCX, TXT, and Markdown (.md). Max 25 MB per file.",
    }),
    el("button", {
      type: "button",
      class: "btn btn-primary",
      text: "Browse Files",
      onClick: (e) => {
        e.stopPropagation();
        fileInput.click();
      },
    }),
  ]);

  const handleFiles = async (fileList) => {
    if (!state.activeWorkspaceId) {
      showToast("Create or select a workspace first.", "error");
      return;
    }
    const files = Array.from(fileList || []);
    if (!files.length) return;

    progressWrap.classList.remove("hidden");
    progressLabel.textContent = `Uploading ${files.length} file(s)...`;
    progressFill.style.width = "0%";

    try {
      const res = await uploadFilesWithProgress(state.activeWorkspaceId, files, (pct) => {
        progressFill.style.width = `${pct}%`;
        progressLabel.textContent = `Uploading ${files.length} file(s)... ${pct}%`;
      });
      const uploadedCount = res.uploaded?.length || 0;
      const dupCount = res.duplicates?.length || 0;
      if (uploadedCount > 0) {
        showToast(`${uploadedCount} document(s) queued for background indexing.`, "success");
      }
      if (dupCount > 0) {
        showToast(`${dupCount} duplicate file(s) skipped.`, "info");
      }
      await loadDocuments();
      render();
    } catch (err) {
      showToast(err.message || "Upload failed.", "error");
    } finally {
      progressWrap.classList.add("hidden");
      fileInput.value = "";
    }
  };

  dropzone.addEventListener("click", () => fileInput.click());
  dropzone.addEventListener("dragover", (e) => {
    e.preventDefault();
    dropzone.classList.add("dragover");
  });
  dropzone.addEventListener("dragleave", () => dropzone.classList.remove("dragover"));
  dropzone.addEventListener("drop", (e) => {
    e.preventDefault();
    dropzone.classList.remove("dragover");
    handleFiles(e.dataTransfer?.files);
  });
  fileInput.addEventListener("change", () => handleFiles(fileInput.files));

  return el("div", { class: "page-body" }, [
    el("div", { class: "page-header" }, [
      el("div", {}, [
        el("h1", { text: "Upload Documents" }),
        el("p", { text: "Files are validated, hashed, stored privately, and processed via Celery + Gemini embeddings." }),
      ]),
    ]),
    fileInput,
    dropzone,
    progressWrap,
    el("div", { class: "card", style: "margin-top:22px;" }, [
      el("h3", { style: "margin-top:0;", text: "Current Workspace Queue" }),
      state.documents.length
        ? el(
            "div",
            { class: "docs-grid" },
            state.documents.slice(0, 9).map((d) => renderDocumentCard(d))
          )
        : el("p", { style: "color:var(--text-muted);", text: "No documents uploaded yet." }),
    ]),
  ]);
}

function renderDocumentPreviewPage(docId) {
  if (!state.previewData || state.previewData.document.id !== docId) {
    openDocumentPreview(docId);
    return el("div", { class: "page-body" }, el("p", { text: "Loading document preview..." }));
  }
  const { document: doc, chunks, total_chunks } = state.previewData;
  return el("div", { class: "page-body" }, [
    el("div", { class: "page-header" }, [
      el("div", {}, [
        el("h1", { text: doc.original_filename }),
        el("p", {
          text: `${doc.file_extension.toUpperCase()} · ${formatBytes(doc.file_size_bytes)} · ${total_chunks} indexed chunks · Embedding: ${doc.embedding_model || "-"}`,
        }),
      ]),
      el("button", {
        type: "button",
        class: "btn btn-secondary",
        text: "Back to Library",
        onClick: () => navigate("/app/documents"),
      }),
    ]),
    el(
      "div",
      { style: "display:flex;flex-direction:column;gap:12px;" },
      chunks.map((ch) =>
        el("div", { class: "card" }, [
          el("div", { class: "doc-meta", style: "margin-bottom:8px;" }, [
            el("span", { class: "badge badge-accent", text: ch.source_locator }),
            el("span", { text: `Chunk #${ch.chunk_index + 1}` }),
          ]),
          el("pre", {
            style: "margin:0;white-space:pre-wrap;font-family:inherit;font-size:0.9rem;line-height:1.6;",
            text: ch.content,
          }),
        ])
      )
    ),
  ]);
}

function renderWorkspacesPage() {
  const nameInput = el("input", { class: "form-input", placeholder: "e.g. Legal Contracts Q4", required: true });
  const descInput = el("input", { class: "form-input", placeholder: "Optional description" });

  const createForm = el(
    "form",
    {
      class: "card",
      style: "margin-bottom:20px;",
      onSubmit: async (e) => {
        e.preventDefault();
        try {
          const ws = await apiFetch("/api/v1/workspaces", {
            method: "POST",
            body: JSON.stringify({
              name: nameInput.value.trim(),
              description: descInput.value.trim() || null,
            }),
          });
          state.activeWorkspaceId = ws.id;
          nameInput.value = "";
          descInput.value = "";
          showToast("Workspace created.", "success");
          await loadWorkspaceData();
          render();
        } catch (err) {
          showToast(err.message || "Failed to create workspace", "error");
        }
      },
    },
    [
      el("h3", { style: "margin-top:0;", text: "Create New Workspace" }),
      el("div", { class: "ws-create-grid" }, [
        el("div", { class: "form-group", style: "margin:0;" }, [
          el("label", { class: "form-label", text: "Name" }),
          nameInput,
        ]),
        el("div", { class: "form-group", style: "margin:0;" }, [
          el("label", { class: "form-label", text: "Description" }),
          descInput,
        ]),
        el("button", { type: "submit", class: "btn btn-primary", text: "Create" }),
      ]),
    ]
  );

  const list = el(
    "div",
    { class: "docs-grid" },
    state.workspaces.map((ws) =>
      el("div", { class: "doc-card" }, [
        el("div", { class: "doc-card-head" }, [
          el("div", { class: "doc-title", text: ws.name }),
          ws.id === state.activeWorkspaceId
            ? el("span", { class: "badge badge-ready", text: "Active" })
            : null,
        ]),
        el("div", { class: "doc-excerpt", text: ws.description || "No description provided." }),
        el("div", { class: "doc-meta" }, [
          el("span", { text: `${ws.document_count} docs (${ws.ready_document_count} ready)` }),
          el("span", { text: `${ws.conversation_count} chats` }),
        ]),
        el("div", { class: "doc-actions" }, [
          el("button", {
            type: "button",
            class: "btn btn-secondary btn-sm",
            text: "Select",
            onClick: async () => {
              state.activeWorkspaceId = ws.id;
              await loadWorkspaceData();
              navigate("/app/chat");
            },
          }),
          el("button", {
            type: "button",
            class: "btn btn-ghost btn-sm",
            text: "Rename",
            onClick: () => {
              const renameInput = el("input", { class: "form-input", value: ws.name });
              openModal("Rename Workspace", renameInput, [
                el("button", { type: "button", class: "btn btn-secondary", text: "Cancel", onClick: closeModal }),
                el("button", {
                  type: "button",
                  class: "btn btn-primary",
                  text: "Save",
                  onClick: async () => {
                    try {
                      await apiFetch(`/api/v1/workspaces/${ws.id}`, {
                        method: "PUT",
                        body: JSON.stringify({ name: renameInput.value.trim(), description: ws.description }),
                      });
                      closeModal();
                      await loadWorkspaceData();
                      render();
                      showToast("Workspace updated.", "success");
                    } catch (err) {
                      showToast(err.message || "Update failed", "error");
                    }
                  },
                }),
              ]);
            },
          }),
          state.workspaces.length > 1
            ? el("button", {
                type: "button",
                class: "btn btn-ghost btn-sm",
                style: "color:var(--danger);",
                text: "Delete",
                onClick: async () => {
                  if (!confirm(`Delete workspace "${ws.name}" and all its documents and chats?`)) return;
                  try {
                    await apiFetch(`/api/v1/workspaces/${ws.id}`, { method: "DELETE" });
                    await loadWorkspaceData();
                    render();
                    showToast("Workspace deleted.", "success");
                  } catch (err) {
                    showToast(err.message || "Delete failed", "error");
                  }
                },
              })
            : null,
        ]),
      ])
    )
  );

  return el("div", { class: "page-body" }, [
    el("div", { class: "page-header" }, [
      el("div", {}, [
        el("h1", { text: "Workspaces" }),
        el("p", { text: "Keep projects, documents, vector collections, and conversations isolated." }),
      ]),
    ]),
    createForm,
    list,
  ]);
}

function renderChatPage() {
  const readyDocs = state.documents.filter((d) => d.status === "READY");
  const modeSelect = el("select", {
    class: "form-select",
    style: "width:auto;padding:6px 10px;font-size:0.84rem;",
    onChange: (e) => {
      state.taskMode = e.target.value;
    },
  });
  const modes = [
    ["qa", "Mode: Grounded Q&A"],
    ["summarize", "Mode: Summarize"],
    ["compare", "Mode: Compare Documents"],
    ["key_points", "Mode: Extract Key Points"],
    ["definitions", "Mode: Key Definitions"],
    ["faqs", "Mode: Generate FAQs"],
    ["explain", "Mode: Technical Explanation"],
    ["evidence", "Mode: Find Supporting Evidence"],
  ];
  for (const [val, label] of modes) {
    const opt = el("option", { value: val, text: label });
    if (val === state.taskMode) opt.selected = true;
    modeSelect.appendChild(opt);
  }

  const toolbar = el("div", { class: "chat-toolbar" }, [
    el("div", { style: "display:flex;gap:10px;align-items:center;flex-wrap:wrap;" }, [
      modeSelect,
      el("span", {
        class: "badge badge-neutral",
        text: state.selectedDocumentIds.length
          ? `${state.selectedDocumentIds.length} selected doc(s)`
          : `All ${readyDocs.length} ready doc(s)`,
      }),
    ]),
    el("div", { style: "display:flex;gap:8px;align-items:center;" }, [
      state.activeConversationId
        ? el("button", {
            type: "button",
            class: "btn btn-ghost btn-sm",
            text: "Clear Chat",
            onClick: async () => {
              if (!confirm("Clear all messages in this conversation?")) return;
              try {
                await apiFetch(`/api/v1/conversations/${state.activeConversationId}`, {
                  method: "PATCH",
                  body: JSON.stringify({ clear_messages: true }),
                });
                state.activeMessages = [];
                state.activeCitations = [];
                showToast("Conversation cleared.", "info");
                render();
              } catch (err) {
                showToast(err.message || "Failed to clear conversation", "error");
              }
            },
          })
        : null,
      el("button", {
        type: "button",
        class: "btn btn-secondary btn-sm",
        text: "Sources Panel",
        onClick: () => {
          if (window.innerWidth <= 1024) {
            state.mobileSourcesOpen = !state.mobileSourcesOpen;
          } else {
            state.sourcesCollapsed = !state.sourcesCollapsed;
          }
          render();
        },
      }),
    ]),
  ]);

  const messagesPane = el("div", { class: "chat-messages" });

  if (!state.activeMessages.length) {
    const suggestions = [
      "Summarize the main findings across the uploaded documents.",
      "What key requirements or metrics are specified in these files?",
      "Compare the methodologies or conclusions across the selected documents.",
      "Extract important definitions and supporting evidence.",
    ];
    messagesPane.appendChild(
      el("div", { class: "chat-welcome" }, [
        el("h2", { style: "margin:0 0 8px;", text: "Ask Questions Across Your Documents" }),
        el("p", {
          style: "color:var(--text-muted);margin:0;",
          text: readyDocs.length
            ? "Select documents in the left sidebar or query the entire workspace with verified citations."
            : "Upload and index at least one document before asking questions.",
        }),
        el(
          "div",
          { class: "suggested-grid" },
          suggestions.map((q) =>
            el("button", {
              type: "button",
              class: "suggested-btn",
              text: q,
              onClick: () => submitQuestion(q),
            })
          )
        ),
      ])
    );
  } else {
    for (let idx = 0; idx < state.activeMessages.length; idx++) {
      const msg = state.activeMessages[idx];
      const row = el("div", { class: `msg-row ${msg.role}` });
      const bubble = el("div", { class: "msg-bubble" });

      if (msg.role === "user") {
        bubble.textContent = msg.content;
        row.appendChild(bubble);
      } else {
        if (msg.streaming && !msg.content) {
          bubble.appendChild(
            el("div", { class: "typing-dots" }, [el("span"), el("span"), el("span")])
          );
        } else {
          if (msg.insufficient_evidence) {
            bubble.appendChild(
              el("div", { style: "margin-bottom:8px;" }, [
                el("span", { class: "badge badge-processing", text: "Insufficient Evidence" }),
              ])
            );
          }
          const mdHost = el("div");
          renderSafeMarkdown(mdHost, msg.content, msg.source_citations || [], (cit) =>
            openDocumentPreview(cit.document_id, cit)
          );
          bubble.appendChild(mdHost);
        }

        if (msg.source_citations?.length) {
          const strip = el(
            "div",
            { class: "citations-strip" },
            msg.source_citations.map((cit) =>
              el("button", {
                type: "button",
                class: "citation-pill-card",
                text: `[${cit.source_id}] ${cit.filename} — ${cit.source_locator}`,
                onClick: () => openDocumentPreview(cit.document_id, cit),
              })
            )
          );
          bubble.appendChild(strip);
        }

        row.appendChild(bubble);

        if (!msg.streaming) {
          const prevUserMsg = [...state.activeMessages.slice(0, idx)]
            .reverse()
            .find((m) => m.role === "user");
          const actions = el("div", { class: "msg-actions" }, [
            el("button", {
              type: "button",
              class: "btn btn-ghost btn-sm",
              text: "Copy",
              onClick: async () => {
                await navigator.clipboard.writeText(msg.content);
                showToast("Answer copied to clipboard.", "success");
              },
            }),
            prevUserMsg
              ? el("button", {
                  type: "button",
                  class: "btn btn-ghost btn-sm",
                  text: "Retry",
                  onClick: () => submitQuestion(prevUserMsg.content),
                })
              : null,
            msg.id && !msg.id.startsWith("temp-")
              ? el("button", {
                  type: "button",
                  class: `btn btn-ghost btn-sm ${msg.feedback_rating === "helpful" ? "badge-ready" : ""}`,
                  text: "Helpful",
                  onClick: () => sendFeedback(msg, "helpful"),
                })
              : null,
            msg.id && !msg.id.startsWith("temp-")
              ? el("button", {
                  type: "button",
                  class: `btn btn-ghost btn-sm ${msg.feedback_rating === "not_helpful" ? "badge-failed" : ""}`,
                  text: "Not Helpful",
                  onClick: () => sendFeedback(msg, "not_helpful"),
                })
              : null,
          ]);
          row.appendChild(actions);
        }
      }
      messagesPane.appendChild(row);
    }
  }

  const textarea = el("textarea", {
    class: "composer-textarea",
    placeholder: "Ask a question grounded in your uploaded documents... (Enter to send, Shift+Enter for newline)",
    rows: "2",
    disabled: state.isStreaming,
  });

  const submitQuestion = async (overrideText = null) => {
    const question = (overrideText ?? textarea.value).trim();
    if (!question || state.isStreaming) return;
    if (!state.activeWorkspaceId) {
      showToast("Please select a workspace first.", "error");
      return;
    }

    if (!overrideText) textarea.value = "";
    state.isStreaming = true;
    state.abortController = new AbortController();

    const userTemp = { id: `temp-u-${Date.now()}`, role: "user", content: question };
    const assistantTemp = {
      id: `temp-a-${Date.now()}`,
      role: "assistant",
      content: "",
      source_citations: [],
      streaming: true,
    };
    state.activeMessages = [...state.activeMessages, userTemp, assistantTemp];
    render();

    const scrollBottom = () => {
      const box = document.querySelector(".chat-messages");
      if (box) box.scrollTop = box.scrollHeight;
    };
    scrollBottom();

    try {
      await streamChat(
        {
          workspace_id: state.activeWorkspaceId,
          question,
          conversation_id: state.activeConversationId,
          selected_document_ids: state.selectedDocumentIds.length ? state.selectedDocumentIds : null,
          task_mode: state.taskMode,
          top_k: state.retrievalPrefs.top_k,
          use_hybrid: state.retrievalPrefs.use_hybrid,
          use_reranker: state.retrievalPrefs.use_reranker,
        },
        {
          signal: state.abortController.signal,
          onMetadata: (meta) => {
            state.activeConversationId = meta.conversation_id;
            assistantTemp.source_citations = meta.citations || [];
            state.activeCitations = meta.citations || [];
            render();
            scrollBottom();
          },
          onToken: (tok) => {
            assistantTemp.content += tok.text || "";
            const bubbles = document.querySelectorAll(".msg-row.assistant .msg-bubble");
            const lastBubble = bubbles[bubbles.length - 1];
            if (lastBubble) {
              renderSafeMarkdown(
                lastBubble,
                assistantTemp.content,
                assistantTemp.source_citations,
                (cit) => openDocumentPreview(cit.document_id, cit)
              );
              if (assistantTemp.source_citations?.length) {
                lastBubble.appendChild(
                  el(
                    "div",
                    { class: "citations-strip" },
                    assistantTemp.source_citations.map((cit) =>
                      el("button", {
                        type: "button",
                        class: "citation-pill-card",
                        text: `[${cit.source_id}] ${cit.filename} — ${cit.source_locator}`,
                        onClick: () => openDocumentPreview(cit.document_id, cit),
                      })
                    )
                  )
                );
              }
            }
            scrollBottom();
          },
          onDone: async (done) => {
            assistantTemp.id = done.assistant_message_id || assistantTemp.id;
            assistantTemp.streaming = false;
            assistantTemp.source_citations = done.citations || assistantTemp.source_citations;
            await loadConversations();
          },
          onError: (err) => {
            assistantTemp.streaming = false;
            showToast(err.message || "Streaming error", "error");
          },
        }
      );
    } catch (err) {
      if (err.name === "AbortError") {
        showToast("Generation stopped.", "info");
      } else {
        showToast(err.message || "Chat request failed.", "error");
      }
      assistantTemp.streaming = false;
    } finally {
      state.isStreaming = false;
      state.abortController = null;
      assistantTemp.streaming = false;
      render();
      scrollBottom();
    }
  };

  textarea.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      submitQuestion();
    }
  });

  const composer = el("div", { class: "chat-composer" }, [
    el("div", { class: "composer-box" }, [
      textarea,
      el("div", { class: "composer-bar" }, [
        el("div", { class: "composer-meta" }, [
          el("button", {
            type: "button",
            class: "btn btn-ghost btn-sm",
            text: "+ Attach Docs",
            onClick: () => navigate("/app/upload"),
          }),
          el("span", { text: "Enter to send · Shift+Enter newline" }),
        ]),
        state.isStreaming
          ? el("button", {
              type: "button",
              class: "btn btn-danger btn-sm",
              text: "Stop Generation",
              onClick: () => state.abortController?.abort(),
            })
          : el("button", {
              type: "button",
              class: "btn btn-primary btn-sm",
              text: "Send Question",
              onClick: () => submitQuestion(),
            }),
      ]),
    ]),
  ]);

  const sourcePanel = el("aside", { class: "source-panel" }, [
    el("div", { class: "source-panel-head" }, [
      el("span", { text: `Retrieved Sources (${state.activeCitations.length})` }),
      el("button", {
        type: "button",
        class: "icon-btn",
        text: "×",
        onClick: () => {
          state.sourcesCollapsed = true;
          state.mobileSourcesOpen = false;
          render();
        },
      }),
    ]),
    el(
      "div",
      { class: "source-panel-body" },
      state.activeCitations.length
        ? state.activeCitations.map((cit) =>
            el("div", { class: "source-card" }, [
              el("div", { class: "source-card-top" }, [
                el("span", { text: `[${cit.source_id}] ${cit.filename}` }),
                el("span", {
                  class: "badge badge-accent",
                  text: `${Math.round((cit.relevance_score || 0) * 100)}%`,
                }),
              ]),
              el("div", { class: "doc-meta", text: cit.source_locator }),
              el("div", { class: "source-snippet", text: cit.snippet }),
              el("button", {
                type: "button",
                class: "btn btn-secondary btn-sm",
                text: "Open Source Preview",
                onClick: () => openDocumentPreview(cit.document_id, cit),
              }),
            ])
          )
        : [
            el("p", {
              style: "color:var(--text-muted);font-size:0.86rem;",
              text: "Citations retrieved for your latest question will appear here with relevance scores and previews.",
            }),
          ]
    ),
  ]);

  const layoutClasses = ["chat-layout"];
  if (state.sourcesCollapsed) layoutClasses.push("sources-collapsed");
  if (state.mobileSourcesOpen) layoutClasses.push("show-mobile-sources");

  return el("div", { class: layoutClasses.join(" ") }, [
    el("div", { class: "chat-main" }, [toolbar, messagesPane, composer]),
    sourcePanel,
  ]);
}

async function sendFeedback(msg, rating) {
  try {
    await apiFetch("/api/v1/feedback", {
      method: "POST",
      body: JSON.stringify({ message_id: msg.id, rating }),
    });
    msg.feedback_rating = rating;
    showToast("Feedback recorded. Thank you!", "success");
    render();
  } catch (err) {
    showToast(err.message || "Failed to save feedback", "error");
  }
}

function renderHistoryPage() {
  const searchInput = el("input", {
    class: "form-input",
    style: "max-width:300px;",
    placeholder: "Search conversations...",
  });
  const tbody = el("tbody");

  const renderRows = () => {
    const q = searchInput.value.trim().toLowerCase();
    const list = q
      ? state.conversations.filter((c) => c.title.toLowerCase().includes(q))
      : state.conversations;
    tbody.replaceChildren(
      ...list.map((c) =>
        el("tr", {}, [
          el("td", { style: "font-weight:600;", text: c.title }),
          el("td", { text: String(c.message_count) }),
          el("td", { text: formatDate(c.last_message_at) }),
          el("td", { style: "display:flex;gap:8px;flex-wrap:wrap;" }, [
            el("button", {
              type: "button",
              class: "btn btn-secondary btn-sm",
              text: "Reopen",
              onClick: () => openConversation(c.id),
            }),
            el("button", {
              type: "button",
              class: "btn btn-ghost btn-sm",
              text: "Rename",
              onClick: () => {
                const inp = el("input", { class: "form-input", value: c.title });
                openModal("Rename Conversation", inp, [
                  el("button", { type: "button", class: "btn btn-secondary", text: "Cancel", onClick: closeModal }),
                  el("button", {
                    type: "button",
                    class: "btn btn-primary",
                    text: "Save",
                    onClick: async () => {
                      try {
                        await apiFetch(`/api/v1/conversations/${c.id}`, {
                          method: "PATCH",
                          body: JSON.stringify({ title: inp.value.trim() }),
                        });
                        closeModal();
                        await loadConversations();
                        showToast("Conversation renamed.", "success");
                        render();
                      } catch (err) {
                        showToast(err.message || "Rename failed", "error");
                      }
                    },
                  }),
                ]);
              },
            }),
            el("a", {
              class: "btn btn-ghost btn-sm",
              href: `/api/v1/conversations/${c.id}/export?format=markdown`,
              text: "Export MD",
            }),
            el("a", {
              class: "btn btn-ghost btn-sm",
              href: `/api/v1/conversations/${c.id}/export?format=json`,
              text: "Export JSON",
            }),
            el("button", {
              type: "button",
              class: "btn btn-ghost btn-sm",
              style: "color:var(--danger);",
              text: "Delete",
              onClick: async () => {
                if (!confirm(`Delete conversation "${c.title}"?`)) return;
                try {
                  await apiFetch(`/api/v1/conversations/${c.id}`, { method: "DELETE" });
                  if (state.activeConversationId === c.id) {
                    state.activeConversationId = null;
                    state.activeMessages = [];
                  }
                  await loadConversations();
                  showToast("Conversation deleted.", "success");
                  render();
                } catch (err) {
                  showToast(err.message || "Delete failed", "error");
                }
              },
            }),
          ]),
        ])
      )
    );
  };

  searchInput.addEventListener("input", renderRows);
  renderRows();

  return el("div", { class: "page-body" }, [
    el("div", { class: "page-header" }, [
      el("div", {}, [
        el("h1", { text: "Conversation History" }),
        el("p", { text: "Search, reopen, rename, export, or delete past conversations." }),
      ]),
      searchInput,
    ]),
    el("div", { class: "card table-wrap" }, [
      el("table", {}, [
        el("thead", {}, [
          el("tr", {}, [
            el("th", { text: "Title" }),
            el("th", { text: "Messages" }),
            el("th", { text: "Last Updated" }),
            el("th", { text: "Actions" }),
          ]),
        ]),
        tbody,
      ]),
    ]),
  ]);
}

async function fetchAnalytics() {
  state.analytics = await apiFetch("/api/v1/analytics/dashboard");
}

function renderAnalyticsPage() {
  if (!state.analytics) {
    fetchAnalytics()
      .then(() => render())
      .catch((err) => showToast(err.message || "Failed to load analytics", "error"));
    return el("div", { class: "page-body" }, el("p", { text: "Loading analytics from MySQL..." }));
  }

  const a = state.analytics;
  return el("div", { class: "page-body" }, [
    el("div", { class: "page-header" }, [
      el("div", {}, [
        el("h1", { text: "Analytics Dashboard" }),
        el("p", { text: "Live metrics queried directly from MySQL document, job, and chat records." }),
      ]),
      el("button", {
        type: "button",
        class: "btn btn-secondary",
        text: "Refresh Metrics",
        onClick: async () => {
          await fetchAnalytics();
          render();
        },
      }),
    ]),
    el("div", { class: "stats-grid" }, [
      ["Total Documents", a.total_documents],
      ["Ready Documents", a.ready_documents],
      ["Processing", a.processing_documents],
      ["Failed", a.failed_documents],
      ["Total Chunks", a.total_chunks],
      ["Conversations", a.total_conversations],
      ["Questions Asked", a.total_questions],
    ].map(([label, val]) =>
      el("div", { class: "stat-card" }, [
        el("div", { class: "stat-label", text: label }),
        el("div", { class: "stat-value", text: String(val) }),
      ])
    )),
    el("div", { style: "display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:18px;" }, [
      el("div", { class: "card table-wrap" }, [
        el("h3", { style: "margin-top:0;", text: "Most Cited Documents" }),
        a.most_used_documents.length
          ? el("table", {}, [
              el("thead", {}, el("tr", {}, [el("th", { text: "Document" }), el("th", { text: "Citations" })])),
              el(
                "tbody",
                {},
                a.most_used_documents.map((d) =>
                  el("tr", {}, [el("td", { text: d.filename }), el("td", { text: String(d.citation_count) })])
                )
              ),
            ])
          : el("p", { style: "color:var(--text-muted);", text: "No citations recorded yet." }),
      ]),
      el("div", { class: "card table-wrap" }, [
        el("h3", { style: "margin-top:0;", text: "Workspace Statistics" }),
        el("table", {}, [
          el(
            "thead",
            {},
            el("tr", {}, [
              el("th", { text: "Workspace" }),
              el("th", { text: "Docs" }),
              el("th", { text: "Ready" }),
              el("th", { text: "Chunks" }),
            ])
          ),
          el(
            "tbody",
            {},
            a.workspace_stats.map((w) =>
              el("tr", {}, [
                el("td", { text: w.name }),
                el("td", { text: String(w.document_count) }),
                el("td", { text: String(w.ready_documents) }),
                el("td", { text: String(w.chunk_count) }),
              ])
            )
          ),
        ]),
      ]),
      el("div", { class: "card table-wrap" }, [
        el("h3", { style: "margin-top:0;", text: "Document Processing History" }),
        a.processing_history.length
          ? el("table", {}, [
              el(
                "thead",
                {},
                el("tr", {}, [el("th", { text: "File" }), el("th", { text: "Type" }), el("th", { text: "Status" })])
              ),
              el(
                "tbody",
                {},
                a.processing_history.map((p) =>
                  el("tr", {}, [
                    el("td", { text: p.filename }),
                    el("td", { text: p.job_type }),
                    el("td", {}, statusBadge(p.status === "COMPLETED" ? "READY" : p.status)),
                  ])
                )
              ),
            ])
          : el("p", { style: "color:var(--text-muted);", text: "No ingestion jobs recorded yet." }),
      ]),
      el("div", { class: "card table-wrap" }, [
        el("h3", { style: "margin-top:0;", text: "Recent Activity" }),
        a.recent_activity.length
          ? el("table", {}, [
              el(
                "thead",
                {},
                el("tr", {}, [el("th", { text: "Action" }), el("th", { text: "Time" })])
              ),
              el(
                "tbody",
                {},
                a.recent_activity.map((r) =>
                  el("tr", {}, [el("td", { text: r.action }), el("td", { text: formatDate(r.created_at) })])
                )
              ),
            ])
          : el("p", { style: "color:var(--text-muted);", text: "No activity recorded yet." }),
      ]),
    ]),
  ]);
}

function renderProfilePage() {
  const nameInput = el("input", { class: "form-input", value: state.user?.full_name || "" });
  const curPass = el("input", { class: "form-input", type: "password", required: true });
  const newPass = el("input", { class: "form-input", type: "password", minlength: "8", required: true });

  return el("div", { class: "page-body" }, [
    el("div", { class: "page-header" }, [
      el("div", {}, [
        el("h1", { text: "User Profile" }),
        el("p", { text: "Manage your account identity and password security." }),
      ]),
    ]),
    el("div", { style: "display:grid;grid-template-columns:repeat(auto-fit,minmax(320px,1fr));gap:20px;" }, [
      el(
        "form",
        {
          class: "card",
          onSubmit: async (e) => {
            e.preventDefault();
            try {
              state.user = await apiFetch("/api/v1/auth/me", {
                method: "PATCH",
                body: JSON.stringify({ full_name: nameInput.value.trim() }),
              });
              showToast("Profile updated.", "success");
              render();
            } catch (err) {
              showToast(err.message || "Update failed", "error");
            }
          },
        },
        [
          el("h3", { style: "margin-top:0;", text: "Account Details" }),
          el("div", { class: "form-group" }, [
            el("label", { class: "form-label", text: "Email" }),
            el("input", { class: "form-input", value: state.user?.email || "", disabled: true }),
          ]),
          el("div", { class: "form-group" }, [
            el("label", { class: "form-label", text: "Full Name" }),
            nameInput,
          ]),
          el("button", { type: "submit", class: "btn btn-primary", text: "Save Profile" }),
        ]
      ),
      el(
        "form",
        {
          class: "card",
          onSubmit: async (e) => {
            e.preventDefault();
            try {
              await apiFetch("/api/v1/auth/change-password", {
                method: "POST",
                body: JSON.stringify({
                  current_password: curPass.value,
                  new_password: newPass.value,
                }),
              });
              showToast("Password changed. Please sign in again.", "success");
              state.user = null;
              navigate("/login");
            } catch (err) {
              showToast(err.message || "Password change failed", "error");
            }
          },
        },
        [
          el("h3", { style: "margin-top:0;", text: "Change Password" }),
          el("div", { class: "form-group" }, [
            el("label", { class: "form-label", text: "Current Password" }),
            curPass,
          ]),
          el("div", { class: "form-group" }, [
            el("label", { class: "form-label", text: "New Password (min 8 chars)" }),
            newPass,
          ]),
          el("button", { type: "submit", class: "btn btn-primary", text: "Update Password" }),
        ]
      ),
    ]),
  ]);
}

function renderSettingsPage() {
  const topKInput = el("input", {
    class: "form-input",
    type: "number",
    min: "1",
    max: "20",
    value: String(state.retrievalPrefs.top_k),
  });
  const hybridCb = el("input", {
    type: "checkbox",
    checked: state.retrievalPrefs.use_hybrid,
  });
  const rerankCb = el("input", {
    type: "checkbox",
    checked: state.retrievalPrefs.use_reranker,
  });

  return el("div", { class: "page-body" }, [
    el("div", { class: "page-header" }, [
      el("div", {}, [
        el("h1", { text: "Settings" }),
        el("p", { text: "Customize interface theme and retrieval parameters." }),
      ]),
    ]),
    el("div", { class: "card", style: "max-width:600px;" }, [
      el("h3", { style: "margin-top:0;", text: "Appearance & RAG Retrieval Preferences" }),
      el("div", { class: "form-group" }, [
        el("label", { class: "form-label", text: "Interface Theme" }),
        el("button", {
          type: "button",
          class: "btn btn-secondary",
          text: `Switch to ${state.theme === "dark" ? "Light" : "Dark"} Theme`,
          onClick: () => {
            applyTheme(state.theme === "dark" ? "light" : "dark");
            render();
          },
        }),
      ]),
      el("div", { class: "form-group" }, [
        el("label", { class: "form-label", text: "Retrieval Top K Passages" }),
        topKInput,
      ]),
      el("div", { class: "form-group" }, [
        el("label", { style: "display:flex;align-items:center;gap:8px;cursor:pointer;" }, [
          hybridCb,
          el("span", { text: "Enable Hybrid Retrieval (ChromaDB Vector + BM25 + RRF)" }),
        ]),
      ]),
      el("div", { class: "form-group" }, [
        el("label", { style: "display:flex;align-items:center;gap:8px;cursor:pointer;" }, [
          rerankCb,
          el("span", { text: "Enable Cross-Encoder / Relevance Reranking" }),
        ]),
      ]),
      el("button", {
        type: "button",
        class: "btn btn-primary",
        text: "Apply Preferences",
        onClick: () => {
          state.retrievalPrefs = {
            top_k: Math.max(1, Math.min(20, Number(topKInput.value) || 6)),
            use_hybrid: hybridCb.checked,
            use_reranker: rerankCb.checked,
          };
          showToast("Retrieval preferences updated.", "success");
        },
      }),
    ]),
  ]);
}

function renderStatusErrorPage(title, subtitle) {
  return el("div", { class: "auth-page" }, [
    el("div", { class: "auth-card", style: "text-align:center;" }, [
      el("h2", { text: title }),
      el("p", { class: "auth-subtitle", text: subtitle }),
      el("button", {
        type: "button",
        class: "btn btn-primary",
        text: "Return Home",
        onClick: () => navigate("/"),
      }),
    ]),
  ]);
}

function render() {
  const root = document.getElementById("app-root");
  const route = state.route;

  if (route === "/") {
    root.replaceChildren(renderLandingView());
    return;
  }
  if (route === "/login") {
    root.replaceChildren(renderAuthView("login"));
    return;
  }
  if (route === "/register") {
    root.replaceChildren(renderAuthView("register"));
    return;
  }
  if (route === "/access-denied") {
    root.replaceChildren(
      renderStatusErrorPage("403 — Access Denied", "You do not have permission to view this resource.")
    );
    return;
  }
  if (route === "/error") {
    root.replaceChildren(
      renderStatusErrorPage("Something went wrong", "Please try again or return to the dashboard.")
    );
    return;
  }

  if (route.startsWith("/app")) {
    if (!state.user) {
      navigate("/login");
      return;
    }

    let pageTitle = "Dashboard";
    let mainNode;
    if (route === "/app" || route === "/app/dashboard") {
      pageTitle = "Dashboard";
      mainNode = renderDashboardPage();
    } else if (route === "/app/chat") {
      pageTitle = "AI Document Chat";
      mainNode = renderChatPage();
    } else if (route === "/app/documents") {
      pageTitle = "Document Library";
      mainNode = renderDocumentLibraryPage();
    } else if (route === "/app/upload") {
      pageTitle = "Upload Documents";
      mainNode = renderUploadPage();
    } else if (route.startsWith("/app/preview/")) {
      pageTitle = "Document Preview";
      mainNode = renderDocumentPreviewPage(route.replace("/app/preview/", ""));
    } else if (route === "/app/workspaces") {
      pageTitle = "Workspaces";
      mainNode = renderWorkspacesPage();
    } else if (route === "/app/history") {
      pageTitle = "Conversation History";
      mainNode = renderHistoryPage();
    } else if (route === "/app/analytics") {
      pageTitle = "Analytics Dashboard";
      mainNode = renderAnalyticsPage();
    } else if (route === "/app/profile") {
      pageTitle = "Profile";
      mainNode = renderProfilePage();
    } else if (route === "/app/settings") {
      pageTitle = "Settings";
      mainNode = renderSettingsPage();
    } else {
      root.replaceChildren(
        renderStatusErrorPage("404 — Page Not Found", "The requested DocuMind view does not exist.")
      );
      return;
    }

    const shell = el("div", { class: "workspace-shell" }, [
      renderSidebar(),
      el("div", { class: "main-column" }, [renderTopbar(pageTitle), mainNode]),
    ]);
    root.replaceChildren(shell);
    return;
  }

  root.replaceChildren(
    renderStatusErrorPage("404 — Page Not Found", "The requested URL was not found.")
  );
}

(async function init() {
  applyTheme(state.theme);
  await bootstrapSession();
  render();
})();
