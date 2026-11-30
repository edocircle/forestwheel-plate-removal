"""Stitch-aligned Admin Dashboard HTML template for Forest Wheel Plate Removal System.

Matches the 'PlateRemoval Admin Dashboard' design theme (#0F172A dark slate sidebar,
#0058bc primary blue, #f8f9ff light canvas, Inter typography) and provides:
1. System Overview (Vehicles by plate, Active users & posts, Total images, Storage usage)
2. User Management & Listings (Active sessions, revoke, delete non-admin accounts)
3. Vehicles Inventory (Cross-account cars by plate number, search, delete)
4. Storage & Image Telemetry (Category breakdown, per-user usage, VPS disk, cache cleanup)
5. Settings & Google OAuth (Admin-only Google OAuth 2.0 credentials & pipeline config)
"""

ADMIN_DASHBOARD_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1.0"/>
<title>PlateRemoval Admin Dashboard — Forest Wheel</title>
<script src="https://cdn.tailwindcss.com?plugins=forms"></script>
<link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700;800&display=swap" rel="stylesheet"/>
<link href="https://fonts.googleapis.com/css2?family=Material+Symbols+Outlined:wght,FILL@100..700,0..1&display=swap" rel="stylesheet"/>
<script>
tailwind.config = {
  theme: {
    extend: {
      colors: {
        "sidebar-bg": "#0F172A",
        "sidebar-border": "#1E293B",
        "sidebar-text": "#94A3B8",
        "primary": "#0058bc",
        "primary-dark": "#00418f",
        "canvas": "#f8f9ff",
        "border-grid": "#E2E8F0",
      },
      fontFamily: {
        sans: ["Inter", "-apple-system", "BlinkMacSystemFont", "sans-serif"]
      }
    }
  }
}
</script>
<style>
  body { font-family: 'Inter', -apple-system, BlinkMacSystemFont, sans-serif; background: #f8f9ff; color: #0b1c30; }
  .material-symbols-outlined { font-variation-settings: 'FILL' 0, 'wght' 450, 'GRAD' 0, 'opsz' 22; vertical-align: middle; }
</style>
</head>
<body class="min-h-screen bg-canvas text-[#0b1c30]">

<!-- ========================================================================= -->
<!-- ADMIN SIGN-IN GATE (Shown when not signed in as Admin #1)                 -->
<!-- ========================================================================= -->
<div id="admin-auth-gate" class="hidden min-h-screen flex items-center justify-center p-4 bg-sidebar-bg">
  <div class="bg-white rounded-3xl max-w-md w-full p-8 space-y-6 shadow-2xl border border-border-grid">
    <div class="text-center space-y-2">
      <div class="w-14 h-14 rounded-2xl bg-[#d8e2ff] text-primary mx-auto flex items-center justify-center">
        <span class="material-symbols-outlined text-3xl">admin_panel_settings</span>
      </div>
      <span class="inline-block px-3 py-0.5 rounded-full bg-[#d8e2ff]/70 text-primary text-[11px] font-bold uppercase tracking-wider">
        Admin Portal
      </span>
      <h1 class="text-2xl font-bold tracking-tight">PlateRemoval Admin</h1>
      <p id="admin-gate-subtitle" class="text-xs text-slate-500">
        Sign in with the primary Admin account (SQLite #1) to access system telemetry, user management, and OAuth settings.
      </p>
    </div>

    <div id="admin-nonadmin-banner" class="hidden p-3.5 rounded-2xl bg-amber-50 border border-amber-200 text-xs text-amber-900 space-y-2">
      <p class="font-semibold">You are currently signed in as <span id="admin-current-email"></span>, which is not the Admin (#1) account.</p>
      <button type="button" onclick="adminSignOut()" class="text-primary font-bold underline">Sign out and switch to Admin</button>
    </div>

    <div class="space-y-3">
      <div>
        <label class="block text-xs font-semibold text-slate-600 uppercase tracking-wider mb-1">Admin Email</label>
        <input id="admin-login-email" type="email" placeholder="admin@forestwheel.com"
               class="w-full px-3.5 py-2.5 rounded-xl bg-slate-50 border border-slate-200 text-sm focus:outline-none focus:border-primary"/>
      </div>
      <div>
        <label class="block text-xs font-semibold text-slate-600 uppercase tracking-wider mb-1">Password</label>
        <input id="admin-login-password" type="password" placeholder="Enter password"
               onkeydown="if(event.key==='Enter') submitAdminLogin();"
               class="w-full px-3.5 py-2.5 rounded-xl bg-slate-50 border border-slate-200 text-sm focus:outline-none focus:border-primary"/>
      </div>
    </div>

    <p id="admin-login-feedback" class="text-xs font-semibold text-rose-600 text-center hidden"></p>

    <button type="button" onclick="submitAdminLogin()"
            class="w-full py-3 rounded-2xl bg-primary hover:bg-primary-dark text-white font-semibold text-sm shadow-md transition-all">
      Sign In to Admin Dashboard
    </button>

    <div class="text-center">
      <a href="/" class="text-xs font-semibold text-slate-500 hover:text-primary">← Back to Plate Studio</a>
    </div>
  </div>
</div>

<!-- ========================================================================= -->
<!-- ADMIN DASHBOARD SHELL (Sidebar + Main Workspace)                          -->
<!-- ========================================================================= -->
<div id="admin-shell" class="hidden min-h-screen flex flex-col lg:flex-row">

  <!-- Left Dark Slate Sidebar (#0F172A) -->
  <aside class="lg:w-64 bg-sidebar-bg text-sidebar-text flex flex-col shrink-0 border-b lg:border-b-0 lg:border-r border-sidebar-border">
    <div class="px-5 py-5 flex items-center justify-between border-b border-sidebar-border">
      <div class="flex items-center gap-3">
        <div class="w-9 h-9 rounded-xl bg-primary text-white flex items-center justify-center font-bold text-sm shadow">
          <span class="material-symbols-outlined text-[20px]">shield_person</span>
        </div>
        <div>
          <span class="text-sm font-bold text-white block leading-tight">PlateRemoval</span>
          <span class="text-[11px] text-sidebar-text">Admin Console</span>
        </div>
      </div>
    </div>

    <nav class="p-3 space-y-1 flex-1 overflow-x-auto lg:overflow-x-visible flex lg:flex-col gap-1 lg:gap-1">
      <button type="button" onclick="switchAdminTab('overview')" id="adm-nav-overview"
              class="adm-nav-btn w-full px-3.5 py-2.5 rounded-xl text-xs font-semibold flex items-center gap-2.5 bg-primary text-white transition-all whitespace-nowrap">
        <span class="material-symbols-outlined text-[19px]">dashboard</span>
        <span>System Overview</span>
      </button>
      <button type="button" onclick="switchAdminTab('users')" id="adm-nav-users"
              class="adm-nav-btn w-full px-3.5 py-2.5 rounded-xl text-xs font-medium text-sidebar-text hover:text-white hover:bg-white/5 flex items-center gap-2.5 transition-all whitespace-nowrap">
        <span class="material-symbols-outlined text-[19px]">group</span>
        <span>User Management</span>
      </button>
      <button type="button" onclick="switchAdminTab('vehicles')" id="adm-nav-vehicles"
              class="adm-nav-btn w-full px-3.5 py-2.5 rounded-xl text-xs font-medium text-sidebar-text hover:text-white hover:bg-white/5 flex items-center gap-2.5 transition-all whitespace-nowrap">
        <span class="material-symbols-outlined text-[19px]">directions_car</span>
        <span>Vehicles (By Plate)</span>
      </button>
      <button type="button" onclick="switchAdminTab('storage')" id="adm-nav-storage"
              class="adm-nav-btn w-full px-3.5 py-2.5 rounded-xl text-xs font-medium text-sidebar-text hover:text-white hover:bg-white/5 flex items-center gap-2.5 transition-all whitespace-nowrap">
        <span class="material-symbols-outlined text-[19px]">hard_drive</span>
        <span>Storage &amp; Telemetry</span>
      </button>
      <button type="button" onclick="switchAdminTab('settings')" id="adm-nav-settings"
              class="adm-nav-btn w-full px-3.5 py-2.5 rounded-xl text-xs font-medium text-sidebar-text hover:text-white hover:bg-white/5 flex items-center gap-2.5 transition-all whitespace-nowrap">
        <span class="material-symbols-outlined text-[19px]">settings</span>
        <span>Settings &amp; OAuth</span>
      </button>
    </nav>

    <div class="p-3 border-t border-sidebar-border space-y-1.5 hidden lg:block">
      <div class="px-3 py-2 rounded-xl bg-white/5">
        <span class="text-[10px] uppercase tracking-wider text-sidebar-text block">Signed in as Admin</span>
        <span id="adm-sidebar-email" class="text-xs font-semibold text-white truncate block">admin@forestwheel.com</span>
      </div>
      <a href="/" class="w-full px-3 py-2 rounded-xl text-xs font-medium text-sidebar-text hover:text-white hover:bg-white/5 flex items-center gap-2 transition-all">
        <span class="material-symbols-outlined text-[18px]">arrow_back</span>
        <span>Open Plate Studio</span>
      </a>
      <button type="button" onclick="adminSignOut()" class="w-full px-3 py-2 rounded-xl text-xs font-medium text-rose-400 hover:bg-rose-500/10 flex items-center gap-2 transition-all text-left">
        <span class="material-symbols-outlined text-[18px]">logout</span>
        <span>Sign Out</span>
      </button>
    </div>
  </aside>

  <!-- Main Content Area -->
  <main class="flex-1 p-5 sm:p-8 max-w-7xl w-full mx-auto space-y-6">
    <!-- Top Header -->
    <div class="flex flex-col sm:flex-row sm:items-center justify-between gap-3 pb-4 border-b border-border-grid">
      <div>
        <h1 id="adm-page-title" class="text-2xl font-bold tracking-tight text-[#0b1c30]">System Overview</h1>
        <p id="adm-page-subtitle" class="text-xs sm:text-sm text-slate-500 mt-0.5">Real-time vehicle inventory, active users, image counts, and storage telemetry.</p>
      </div>
      <div class="flex items-center gap-2.5">
        <span id="adm-storage-mode-badge" class="px-3 py-1 rounded-full text-xs font-bold bg-emerald-50 text-emerald-700 border border-emerald-200">
          Local Storage
        </span>
        <button type="button" onclick="loadAdminDashboard()" class="px-3.5 py-1.5 rounded-xl bg-white hover:bg-slate-50 border border-border-grid text-xs font-semibold flex items-center gap-1.5 shadow-2xs">
          <span class="material-symbols-outlined text-[16px]">refresh</span>
          <span>Refresh</span>
        </button>
      </div>
    </div>

    <!-- =================================================================== -->
    <!-- TAB 1: SYSTEM OVERVIEW                                              -->
    <!-- =================================================================== -->
    <section id="adm-sec-overview" class="space-y-6">
      <!-- 4 KPI Cards -->
      <div class="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-4 gap-4">
        <div class="bg-white rounded-2xl p-5 border border-border-grid shadow-2xs">
          <div class="flex items-center justify-between">
            <span class="text-xs font-semibold text-slate-500 uppercase tracking-wider">Cars (By Plate)</span>
            <span class="w-8 h-8 rounded-xl bg-[#d8e2ff] text-primary flex items-center justify-center">
              <span class="material-symbols-outlined text-[18px]">directions_car</span>
            </span>
          </div>
          <p id="kpi-total-cars" class="text-3xl font-bold mt-2">0</p>
          <p id="kpi-cars-sub" class="text-xs text-slate-500 mt-1">Across all accounts</p>
        </div>

        <div class="bg-white rounded-2xl p-5 border border-border-grid shadow-2xs">
          <div class="flex items-center justify-between">
            <span class="text-xs font-semibold text-slate-500 uppercase tracking-wider">Active Users &amp; Posts</span>
            <span class="w-8 h-8 rounded-xl bg-emerald-50 text-emerald-600 flex items-center justify-center">
              <span class="material-symbols-outlined text-[18px]">group</span>
            </span>
          </div>
          <p id="kpi-active-users" class="text-3xl font-bold mt-2">0</p>
          <p id="kpi-users-sub" class="text-xs text-slate-500 mt-1">0 registered • 0 active sessions</p>
        </div>

        <div class="bg-white rounded-2xl p-5 border border-border-grid shadow-2xs">
          <div class="flex items-center justify-between">
            <span class="text-xs font-semibold text-slate-500 uppercase tracking-wider">Total Images Uploaded</span>
            <span class="w-8 h-8 rounded-xl bg-cyan-50 text-cyan-600 flex items-center justify-center">
              <span class="material-symbols-outlined text-[18px]">photo_library</span>
            </span>
          </div>
          <p id="kpi-total-images" class="text-3xl font-bold mt-2">0</p>
          <p id="kpi-images-sub" class="text-xs text-slate-500 mt-1">0 ready • 0 review • 0 originals</p>
        </div>

        <div class="bg-white rounded-2xl p-5 border border-border-grid shadow-2xs">
          <div class="flex items-center justify-between">
            <span class="text-xs font-semibold text-slate-500 uppercase tracking-wider">Storage Usage</span>
            <span class="w-8 h-8 rounded-xl bg-amber-50 text-amber-600 flex items-center justify-center">
              <span class="material-symbols-outlined text-[18px]">hard_drive</span>
            </span>
          </div>
          <p id="kpi-storage-used" class="text-3xl font-bold mt-2">0 MB</p>
          <p id="kpi-storage-sub" class="text-xs text-slate-500 mt-1">VPS Disk: —</p>
        </div>
      </div>

      <!-- Two Column Summary: Active Users + Recent Audit Events -->
      <div class="grid grid-cols-1 xl:grid-cols-12 gap-6">
        <div class="xl:col-span-7 bg-white rounded-2xl border border-border-grid overflow-hidden">
          <div class="px-5 py-4 border-b border-border-grid flex items-center justify-between">
            <h2 class="text-sm font-bold">Active Users &amp; Their Posts</h2>
            <button type="button" onclick="switchAdminTab('users')" class="text-xs font-semibold text-primary hover:underline">View All</button>
          </div>
          <div class="overflow-x-auto">
            <table class="w-full text-left text-xs">
              <thead class="bg-slate-50 text-slate-500 uppercase tracking-wider text-[11px]">
                <tr>
                  <th class="px-4 py-3">User</th>
                  <th class="px-4 py-3">Cars Posted</th>
                  <th class="px-4 py-3">Images</th>
                  <th class="px-4 py-3">Storage</th>
                  <th class="px-4 py-3">Sessions</th>
                </tr>
              </thead>
              <tbody id="ov-users-tbody" class="divide-y divide-border-grid"></tbody>
            </table>
          </div>
        </div>

        <div class="xl:col-span-5 bg-white rounded-2xl border border-border-grid overflow-hidden">
          <div class="px-5 py-4 border-b border-border-grid">
            <h2 class="text-sm font-bold">Recent Security &amp; Login Events</h2>
          </div>
          <div id="ov-audit-list" class="divide-y divide-border-grid max-h-96 overflow-y-auto text-xs"></div>
        </div>
      </div>
    </section>

    <!-- =================================================================== -->
    <!-- TAB 2: USER MANAGEMENT & LISTINGS                                   -->
    <!-- =================================================================== -->
    <section id="adm-sec-users" class="hidden space-y-4">
      <div class="bg-white rounded-2xl border border-border-grid overflow-hidden">
        <div class="px-5 py-4 border-b border-border-grid flex flex-wrap items-center justify-between gap-3">
          <h2 class="text-sm font-bold">Registered Accounts &amp; Listings</h2>
          <input id="adm-user-search" type="text" oninput="renderAdminUsers()" placeholder="Filter by email..."
                 class="px-3.5 py-1.5 rounded-xl bg-slate-50 border border-border-grid text-xs w-60 focus:outline-none focus:border-primary"/>
        </div>
        <div class="overflow-x-auto">
          <table class="w-full text-left text-xs">
            <thead class="bg-slate-50 text-slate-500 uppercase tracking-wider text-[11px]">
              <tr>
                <th class="px-4 py-3">ID</th>
                <th class="px-4 py-3">Account Email</th>
                <th class="px-4 py-3">Auth Provider</th>
                <th class="px-4 py-3">Cars</th>
                <th class="px-4 py-3">Images</th>
                <th class="px-4 py-3">Storage</th>
                <th class="px-4 py-3">Active Sessions</th>
                <th class="px-4 py-3">Last Login</th>
                <th class="px-4 py-3 text-right">Actions</th>
              </tr>
            </thead>
            <tbody id="adm-users-tbody" class="divide-y divide-border-grid"></tbody>
          </table>
        </div>
      </div>
    </section>

    <!-- =================================================================== -->
    <!-- TAB 3: VEHICLES INVENTORY (BY PLATE NUMBER)                         -->
    <!-- =================================================================== -->
    <section id="adm-sec-vehicles" class="hidden space-y-4">
      <div class="bg-white rounded-2xl border border-border-grid overflow-hidden">
        <div class="px-5 py-4 border-b border-border-grid flex flex-wrap items-center justify-between gap-3">
          <h2 class="text-sm font-bold">All Vehicles Grouped by Plate Number</h2>
          <input id="adm-vehicle-search" type="text" oninput="renderAdminVehicles()" placeholder="Search plate, model, or owner..."
                 class="px-3.5 py-1.5 rounded-xl bg-slate-50 border border-border-grid text-xs w-64 focus:outline-none focus:border-primary"/>
        </div>
        <div class="overflow-x-auto">
          <table class="w-full text-left text-xs">
            <thead class="bg-slate-50 text-slate-500 uppercase tracking-wider text-[11px]">
              <tr>
                <th class="px-4 py-3">Plate Number</th>
                <th class="px-4 py-3">Vehicle Model</th>
                <th class="px-4 py-3">Owner</th>
                <th class="px-4 py-3">Ready</th>
                <th class="px-4 py-3">Review</th>
                <th class="px-4 py-3">Originals</th>
                <th class="px-4 py-3">Size</th>
                <th class="px-4 py-3 text-right">Actions</th>
              </tr>
            </thead>
            <tbody id="adm-vehicles-tbody" class="divide-y divide-border-grid"></tbody>
          </table>
        </div>
      </div>
    </section>

    <!-- =================================================================== -->
    <!-- TAB 4: STORAGE & IMAGE TELEMETRY                                    -->
    <!-- =================================================================== -->
    <section id="adm-sec-storage" class="hidden space-y-6">
      <div class="grid grid-cols-1 md:grid-cols-2 gap-6">
        <div class="bg-white rounded-2xl p-6 border border-border-grid space-y-4">
          <h2 class="text-sm font-bold">Storage Breakdown by Folder</h2>
          <div id="adm-storage-categories" class="space-y-3 text-xs"></div>
        </div>

        <div class="bg-white rounded-2xl p-6 border border-border-grid space-y-4">
          <h2 class="text-sm font-bold">VPS Disk &amp; Maintenance</h2>
          <div id="adm-vps-disk-box" class="p-4 rounded-xl bg-slate-50 border border-border-grid text-xs space-y-2"></div>
          <div class="flex flex-wrap gap-2.5 pt-2">
            <button type="button" onclick="adminClearCache()"
                    class="px-4 py-2 rounded-xl bg-amber-50 hover:bg-amber-100 text-amber-900 border border-amber-200 text-xs font-semibold transition-all">
              Clear Covered Image Cache
            </button>
          </div>
          <p id="adm-storage-feedback" class="text-xs font-semibold text-emerald-700 hidden"></p>
        </div>
      </div>
    </section>

    <!-- =================================================================== -->
    <!-- TAB 5: SETTINGS & GOOGLE OAUTH                                      -->
    <!-- =================================================================== -->
    <section id="adm-sec-settings" class="hidden space-y-6">
      <div class="grid grid-cols-1 lg:grid-cols-2 gap-6">
        <div class="bg-white rounded-2xl p-6 border border-border-grid space-y-4">
          <div>
            <h2 class="text-sm font-bold">Google OAuth 2.0 Site Configuration</h2>
            <p class="text-xs text-slate-500 mt-0.5">Configure Google Sign-In for all dealership accounts. Redirect URI:</p>
            <code id="adm-oauth-redirect-uri" class="block mt-1.5 px-3 py-1.5 rounded-lg bg-slate-50 border border-border-grid text-[11px] font-mono select-all"></code>
          </div>
          <div>
            <label class="block text-[11px] font-semibold text-slate-600 uppercase tracking-wider mb-1">Google OAuth Client ID</label>
            <input id="adm-oauth-client-id" type="text" placeholder="1234567890-abc...apps.googleusercontent.com"
                   class="w-full px-3 py-2 rounded-xl bg-slate-50 border border-border-grid text-xs font-mono"/>
          </div>
          <div>
            <label class="block text-[11px] font-semibold text-slate-600 uppercase tracking-wider mb-1">Google OAuth Client Secret</label>
            <input id="adm-oauth-client-secret" type="password" placeholder="GOCSPX-..."
                   class="w-full px-3 py-2 rounded-xl bg-slate-50 border border-border-grid text-xs font-mono"/>
          </div>
          <p id="adm-oauth-feedback" class="text-xs font-semibold hidden"></p>
          <button type="button" onclick="saveAdminOAuth()"
                  class="px-5 py-2.5 rounded-xl bg-primary hover:bg-primary-dark text-white text-xs font-semibold shadow-sm">
            Save Google OAuth Credentials
          </button>
        </div>

        <div class="bg-white rounded-2xl p-6 border border-border-grid space-y-4">
          <h2 class="text-sm font-bold">Active Pipeline &amp; Storage Runtime Config</h2>
          <div id="adm-runtime-config-list" class="divide-y divide-border-grid text-xs"></div>
        </div>
      </div>
    </section>
  </main>
</div>

<script>
  let adminData = null;
  let activeAdminTab = 'overview';

  function fmtBytes(bytes) {
    const b = Number(bytes || 0);
    if (b < 1024) return b + ' B';
    if (b < 1024 * 1024) return (b / 1024).toFixed(1) + ' KB';
    if (b < 1024 * 1024 * 1024) return (b / (1024 * 1024)).toFixed(2) + ' MB';
    return (b / (1024 * 1024 * 1024)).toFixed(2) + ' GB';
  }

  function switchAdminTab(tab) {
    activeAdminTab = tab;
    const titles = {
      overview: ['System Overview', 'Real-time vehicle inventory, active users, image counts, and storage telemetry.'],
      users: ['User Management & Listings', 'Manage registered dealership accounts, active sessions, and per-user usage.'],
      vehicles: ['Vehicles Inventory (By Plate)', 'Inspect and manage all vehicle groups across every user account.'],
      storage: ['Storage & Image Telemetry', 'Monitor disk space across originals, framed outputs, review queue, and cache.'],
      settings: ['Settings & Google OAuth', 'Manage site-wide Google OAuth 2.0 credentials and pipeline configuration.']
    };
    const [t, sub] = titles[tab] || titles.overview;
    document.getElementById('adm-page-title').textContent = t;
    document.getElementById('adm-page-subtitle').textContent = sub;

    ['overview', 'users', 'vehicles', 'storage', 'settings'].forEach(k => {
      document.getElementById('adm-sec-' + k).classList.toggle('hidden', k !== tab);
      const btn = document.getElementById('adm-nav-' + k);
      btn.className = (k === tab)
        ? 'adm-nav-btn w-full px-3.5 py-2.5 rounded-xl text-xs font-semibold flex items-center gap-2.5 bg-primary text-white transition-all whitespace-nowrap'
        : 'adm-nav-btn w-full px-3.5 py-2.5 rounded-xl text-xs font-medium text-sidebar-text hover:text-white hover:bg-white/5 flex items-center gap-2.5 transition-all whitespace-nowrap';
    });
  }

  async function loadAdminDashboard() {
    const res = await fetch('/api/admin/overview', { credentials: 'same-origin' });
    if (res.status === 401 || res.status === 403) {
      const profRes = await fetch('/api/profile', { credentials: 'same-origin' });
      const profData = profRes.ok ? (await profRes.json()).profile : {};
      document.getElementById('admin-shell').classList.add('hidden');
      document.getElementById('admin-auth-gate').classList.remove('hidden');
      const nonAdmin = document.getElementById('admin-nonadmin-banner');
      if (profData && profData.is_logged_in && !profData.is_admin) {
        document.getElementById('admin-current-email').textContent = profData.email || 'user';
        nonAdmin.classList.remove('hidden');
      } else {
        nonAdmin.classList.add('hidden');
      }
      return;
    }
    if (!res.ok) return;
    adminData = await res.json();
    document.getElementById('admin-auth-gate').classList.add('hidden');
    document.getElementById('admin-shell').classList.remove('hidden');
    renderAdminDashboard();
  }

  function renderAdminDashboard() {
    if (!adminData) return;
    const s = adminData.summary;
    document.getElementById('adm-sidebar-email').textContent = adminData.admin_email || 'Admin #1';
    document.getElementById('adm-storage-mode-badge').textContent =
      s.storage_backend === 's3' ? `S3 Object Storage (${s.s3_bucket})` : 'Local VPS Storage';

    document.getElementById('kpi-total-cars').textContent = s.total_cars;
    document.getElementById('kpi-cars-sub').textContent = `${s.total_ready_cars} ready • ${s.total_review_cars} with review`;
    document.getElementById('kpi-active-users').textContent = `${s.active_users_with_posts} / ${s.total_users}`;
    document.getElementById('kpi-users-sub').textContent = `${s.total_users} registered • ${s.total_active_sessions} active sessions`;
    document.getElementById('kpi-total-images').textContent = s.total_images;
    document.getElementById('kpi-images-sub').textContent = `${s.total_output_images} ready • ${s.total_review_images} review • ${s.total_inbox_images} originals`;
    document.getElementById('kpi-storage-used').textContent = fmtBytes(s.total_storage_bytes);
    if (s.disk_total_bytes > 0) {
      document.getElementById('kpi-storage-sub').textContent =
        `VPS Disk: ${fmtBytes(s.disk_used_bytes)} / ${fmtBytes(s.disk_total_bytes)} (${fmtBytes(s.disk_free_bytes)} free)`;
    }

    // Overview users table
    document.getElementById('ov-users-tbody').innerHTML = (adminData.users || []).map(u => `
      <tr>
        <td class="px-4 py-3 font-semibold">${u.email} ${u.id === 1 ? '<span class="ml-1 px-1.5 py-0.5 rounded bg-[#d8e2ff] text-primary text-[10px]">Admin</span>' : ''}</td>
        <td class="px-4 py-3">${u.cars_count}</td>
        <td class="px-4 py-3">${u.images_count}</td>
        <td class="px-4 py-3">${fmtBytes(u.storage_bytes)}</td>
        <td class="px-4 py-3">${u.active_sessions}</td>
      </tr>
    `).join('');

    // Recent audit logs
    document.getElementById('ov-audit-list').innerHTML = (adminData.audit_logs || []).map(ev => `
      <div class="px-4 py-2.5 flex items-center justify-between gap-2">
        <div class="min-w-0">
          <span class="px-2 py-0.5 rounded bg-slate-100 font-bold text-[10px] uppercase mr-1.5">${ev.event_type}</span>
          <span class="text-slate-700">${ev.email || ''}</span>
          ${ev.detail ? `<p class="text-[11px] text-slate-500 truncate">${ev.detail}</p>` : ''}
        </div>
        <span class="text-[10px] text-slate-400 shrink-0">${(ev.created_at || '').slice(0, 19).replace('T', ' ')}</span>
      </div>
    `).join('') || '<p class="p-4 text-slate-500">No events recorded yet.</p>';

    renderAdminUsers();
    renderAdminVehicles();
    renderAdminStorage();
    renderAdminSettings();
  }

  function renderAdminUsers() {
    const q = (document.getElementById('adm-user-search')?.value || '').trim().toLowerCase();
    const list = (adminData.users || []).filter(u => !q || u.email.toLowerCase().includes(q));
    document.getElementById('adm-users-tbody').innerHTML = list.map(u => `
      <tr>
        <td class="px-4 py-3 font-mono text-slate-500">#${u.id}</td>
        <td class="px-4 py-3 font-semibold">${u.email} ${u.id === 1 ? '<span class="ml-1 px-1.5 py-0.5 rounded bg-[#d8e2ff] text-primary text-[10px]">Admin</span>' : ''}</td>
        <td class="px-4 py-3 uppercase text-[10px] font-bold">${u.auth_provider}</td>
        <td class="px-4 py-3">${u.cars_count}</td>
        <td class="px-4 py-3">${u.images_count}</td>
        <td class="px-4 py-3">${fmtBytes(u.storage_bytes)}</td>
        <td class="px-4 py-3">${u.active_sessions}</td>
        <td class="px-4 py-3 text-slate-500">${(u.last_login_at || '—').slice(0, 19).replace('T', ' ')}</td>
        <td class="px-4 py-3 text-right space-x-2">
          <button type="button" onclick="revokeUserSessions(${u.id})" class="text-primary font-semibold hover:underline">Revoke Sessions</button>
          ${u.id !== 1 ? `<button type="button" onclick="deleteAdminUser(${u.id}, '${u.email}')" class="text-rose-600 font-semibold hover:underline">Delete</button>` : ''}
        </td>
      </tr>
    `).join('');
  }

  function renderAdminVehicles() {
    const q = (document.getElementById('adm-vehicle-search')?.value || '').trim().toLowerCase();
    const list = (adminData.vehicles || []).filter(v =>
      !q || v.plate_display.toLowerCase().includes(q) || v.car_model.toLowerCase().includes(q) || v.owner_email.toLowerCase().includes(q)
    );
    document.getElementById('adm-vehicles-tbody').innerHTML = list.map(v => `
      <tr>
        <td class="px-4 py-3"><span class="px-2.5 py-1 rounded-lg bg-[#d8e2ff] text-primary font-bold uppercase">${v.plate_display}</span></td>
        <td class="px-4 py-3 font-semibold">${v.car_model || '—'}</td>
        <td class="px-4 py-3 text-slate-600">${v.owner_email}</td>
        <td class="px-4 py-3 text-emerald-700 font-semibold">${v.output_count}</td>
        <td class="px-4 py-3 text-amber-700 font-semibold">${v.review_count}</td>
        <td class="px-4 py-3 text-slate-500">${v.inbox_count}</td>
        <td class="px-4 py-3">${fmtBytes(v.storage_bytes)}</td>
        <td class="px-4 py-3 text-right">
          <button type="button" onclick="deleteAdminVehicle(${v.user_id}, '${v.car_id}')" class="text-rose-600 font-semibold hover:underline">Delete</button>
        </td>
      </tr>
    `).join('') || '<tr><td colspan="8" class="px-4 py-6 text-center text-slate-500">No vehicles found.</td></tr>';
  }

  function renderAdminStorage() {
    const s = adminData.summary;
    const cats = [
      ['Framed Output Photos (output/)', s.output_bytes, 'bg-primary'],
      ['Original Uploaded Photos (inbox/)', s.inbox_bytes, 'bg-cyan-500'],
      ['Pending Review Photos (review/)', s.review_bytes, 'bg-amber-500'],
      ['Covered Cache (_covered_cache/)', s.cache_bytes, 'bg-slate-400'],
      ['Accounts SQLite & Metadata', s.db_bytes, 'bg-emerald-500']
    ];
    const maxB = Math.max(1, s.total_storage_bytes);
    document.getElementById('adm-storage-categories').innerHTML = cats.map(([label, bytes, color]) => {
      const pct = Math.min(100, Math.round((bytes / maxB) * 100));
      return `
        <div>
          <div class="flex justify-between mb-1"><span class="font-medium">${label}</span><span class="font-bold">${fmtBytes(bytes)}</span></div>
          <div class="w-full h-2 rounded-full bg-slate-100 overflow-hidden"><div class="h-full ${color}" style="width:${pct}%"></div></div>
        </div>
      `;
    }).join('');

    const usedPct = s.disk_total_bytes ? Math.round((s.disk_used_bytes / s.disk_total_bytes) * 100) : 0;
    document.getElementById('adm-vps-disk-box').innerHTML = `
      <div class="flex justify-between"><span>Total VPS Disk</span><strong>${fmtBytes(s.disk_total_bytes)}</strong></div>
      <div class="flex justify-between"><span>Used on VPS Disk</span><strong>${fmtBytes(s.disk_used_bytes)} (${usedPct}%)</strong></div>
      <div class="flex justify-between"><span>Free Space</span><strong class="text-emerald-700">${fmtBytes(s.disk_free_bytes)}</strong></div>
    `;
  }

  function renderAdminSettings() {
    document.getElementById('adm-oauth-redirect-uri').textContent = window.location.origin + '/api/auth/google/callback';
    const cfg = adminData.runtime_config || {};
    const cidInput = document.getElementById('adm-oauth-client-id');
    if (cidInput && cfg.google_client_id && !cidInput.value) cidInput.value = cfg.google_client_id;

    const rows = [
      ['Storage Backend', cfg.storage_backend],
      ['Upload Max Long Edge', `${cfg.upload_max_px} px (JPEG quality ${cfg.upload_jpeg_quality})`],
      ['Output JPEG Quality', cfg.output_jpeg_quality],
      ['Plate Detection Threshold', cfg.confidence_threshold],
      ['Max Inference Size', `${cfg.max_inference_size} px`],
      ['YOLO Weights Path', cfg.weights_path]
    ];
    document.getElementById('adm-runtime-config-list').innerHTML = rows.map(([k, v]) => `
      <div class="py-2.5 flex justify-between gap-4"><span class="text-slate-500">${k}</span><span class="font-semibold font-mono text-right">${v}</span></div>
    `).join('');
  }

  async function submitAdminLogin() {
    const email = document.getElementById('admin-login-email').value.trim();
    const password = document.getElementById('admin-login-password').value;
    const fb = document.getElementById('admin-login-feedback');
    const res = await fetch('/api/profile/login', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      credentials: 'same-origin',
      body: JSON.stringify({ email, password })
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      fb.textContent = data.detail || 'Sign in failed.';
      fb.classList.remove('hidden');
      return;
    }
    fb.classList.add('hidden');
    await loadAdminDashboard();
  }

  async function adminSignOut() {
    await fetch('/api/profile/logout', { method: 'POST', credentials: 'same-origin' });
    await loadAdminDashboard();
  }

  async function revokeUserSessions(uid) {
    await fetch(`/api/admin/users/${uid}/revoke-sessions`, { method: 'POST', credentials: 'same-origin' });
    await loadAdminDashboard();
  }

  async function deleteAdminUser(uid, email) {
    if (!confirm(`Delete account #${uid} (${email}) and all its photos?`)) return;
    await fetch(`/api/admin/users/${uid}`, { method: 'DELETE', credentials: 'same-origin' });
    await loadAdminDashboard();
  }

  async function deleteAdminVehicle(uid, carId) {
    if (!confirm(`Delete vehicle ${carId} (Account #${uid})?`)) return;
    await fetch(`/api/admin/cars/${uid}/${encodeURIComponent(carId)}`, { method: 'DELETE', credentials: 'same-origin' });
    await loadAdminDashboard();
  }

  async function adminClearCache() {
    const res = await fetch('/api/admin/storage/clear-cache', { method: 'POST', credentials: 'same-origin' });
    const data = await res.json().catch(() => ({}));
    const fb = document.getElementById('adm-storage-feedback');
    fb.textContent = `Cleared ${fmtBytes(data.freed_bytes || 0)} of covered image cache.`;
    fb.classList.remove('hidden');
    await loadAdminDashboard();
  }

  async function saveAdminOAuth() {
    const cid = document.getElementById('adm-oauth-client-id').value.trim();
    const sec = document.getElementById('adm-oauth-client-secret').value.trim();
    const fb = document.getElementById('adm-oauth-feedback');
    const res = await fetch('/api/profile/oauth-config', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      credentials: 'same-origin',
      body: JSON.stringify({ google_client_id: cid, google_client_secret: sec })
    });
    const data = await res.json().catch(() => ({}));
    fb.textContent = res.ok ? 'Saved Google OAuth 2.0 credentials!' : (data.detail || 'Save failed.');
    fb.className = res.ok ? 'text-xs font-semibold text-emerald-700' : 'text-xs font-semibold text-rose-600';
    fb.classList.remove('hidden');
    if (res.ok) await loadAdminDashboard();
  }

  window.addEventListener('DOMContentLoaded', loadAdminDashboard);
</script>
</body>
</html>
"""
