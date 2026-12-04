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
          <div class="flex items-center gap-3">
            <h2 class="text-sm font-bold">Registered Accounts &amp; Listings</h2>
            <span id="adm-users-feedback" class="text-xs font-semibold hidden"></span>
          </div>
          <input id="adm-user-search" type="text" oninput="renderAdminUsers()" placeholder="Filter by email..."
                 class="px-3.5 py-1.5 rounded-xl bg-slate-50 border border-border-grid text-xs w-60 focus:outline-none focus:border-primary"/>
        </div>
        <div class="overflow-x-auto">
          <table class="w-full text-left text-xs">
            <thead class="bg-slate-50 text-slate-500 uppercase tracking-wider text-[11px]">
              <tr>
                <th class="px-4 py-3">ID</th>
                <th class="px-4 py-3">Account Email</th>
                <th class="px-4 py-3">Role &amp; Access</th>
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
      <div class="bg-white rounded-2xl border border-border-grid p-4 sm:p-5 space-y-4">
        <div class="flex flex-wrap items-center justify-between gap-3">
          <div class="flex items-center gap-3">
            <h2 class="text-sm font-bold">All Vehicles Grouped by Plate Number</h2>
            <div class="inline-flex bg-slate-100 p-0.5 rounded-xl border border-border-grid">
              <button type="button" onclick="setVehicleViewMode('gallery')" id="adm-veh-view-gallery"
                      class="px-3 py-1 rounded-lg text-xs font-semibold bg-white text-primary shadow-2xs flex items-center gap-1">
                <span class="material-symbols-outlined text-[15px]">grid_view</span>
                <span>Gallery</span>
              </button>
              <button type="button" onclick="setVehicleViewMode('table')" id="adm-veh-view-table"
                      class="px-3 py-1 rounded-lg text-xs font-medium text-slate-600 hover:text-slate-900 flex items-center gap-1">
                <span class="material-symbols-outlined text-[15px]">table_rows</span>
                <span>Table</span>
              </button>
            </div>
          </div>

          <div class="flex flex-wrap items-center gap-2">
            <input id="adm-vehicle-search" type="text" oninput="renderAdminVehicles()" placeholder="Search plate, model, or owner..."
                   class="px-3.5 py-1.5 rounded-xl bg-slate-50 border border-border-grid text-xs w-60 focus:outline-none focus:border-primary"/>
            <button type="button" onclick="toggleSelectAllAdminVehicles()" id="adm-btn-select-all-veh"
                    class="px-3 py-1.5 rounded-xl bg-slate-100 hover:bg-slate-200 text-xs font-semibold text-slate-700">
              Select All
            </button>
            <button type="button" onclick="bulkDeleteAdminVehicles()" id="adm-btn-bulk-delete-veh"
                    class="hidden px-3.5 py-1.5 rounded-xl bg-rose-600 hover:bg-rose-700 text-white text-xs font-semibold flex items-center gap-1 shadow-2xs">
              <span class="material-symbols-outlined text-[15px]">delete_sweep</span>
              <span id="adm-lbl-bulk-delete">Bulk Delete (0)</span>
            </button>
          </div>
        </div>

        <!-- Gallery View (Thumbnails + Bulk Select + Hide/Show Post) -->
        <div id="adm-vehicles-gallery" class="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-4"></div>

        <!-- Table View -->
        <div id="adm-vehicles-table-wrap" class="hidden overflow-x-auto border border-border-grid rounded-xl">
          <table class="w-full text-left text-xs">
            <thead class="bg-slate-50 text-slate-500 uppercase tracking-wider text-[11px]">
              <tr>
                <th class="px-3 py-3 w-8"></th>
                <th class="px-4 py-3">Plate Number</th>
                <th class="px-4 py-3">Vehicle Model</th>
                <th class="px-4 py-3">Owner</th>
                <th class="px-4 py-3">Status</th>
                <th class="px-4 py-3">Ready / Rev / Orig</th>
                <th class="px-4 py-3">Size</th>
                <th class="px-4 py-3 text-right">Actions</th>
              </tr>
            </thead>
            <tbody id="adm-vehicles-tbody" class="divide-y divide-border-grid"></tbody>
          </table>
        </div>
      </div>
    </section>

    <!-- Full Image Preview Modal for Admin Vehicles Gallery -->
    <div id="adm-image-preview-modal" class="fixed inset-0 z-50 hidden bg-black/75 backdrop-blur-xs flex items-center justify-center p-4" onclick="closeAdminImagePreview()">
      <div class="relative max-w-4xl w-full bg-white rounded-2xl overflow-hidden shadow-2xl" onclick="event.stopPropagation()">
        <div class="px-4 py-3 border-b border-border-grid flex items-center justify-between">
          <span id="adm-preview-caption" class="text-xs font-bold text-slate-700">Preview</span>
          <button type="button" onclick="closeAdminImagePreview()" class="w-8 h-8 rounded-full bg-slate-100 hover:bg-slate-200 flex items-center justify-center">
            <span class="material-symbols-outlined text-[18px]">close</span>
          </button>
        </div>
        <div class="bg-slate-950 flex items-center justify-center max-h-[80vh]">
          <img id="adm-preview-img" src="" alt="Admin Preview" class="max-h-[80vh] w-auto object-contain"/>
        </div>
      </div>
    </div>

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

        <div class="lg:col-span-2 bg-white rounded-2xl p-6 border border-border-grid space-y-4">
          <div class="flex flex-wrap items-center justify-between gap-2">
            <div>
              <h2 class="text-sm font-bold">Email OTP Activation &amp; SMTP Server</h2>
              <p class="text-xs text-slate-500 mt-0.5">Send a 6-digit OTP to new users before they can sign in.</p>
            </div>
            <label class="flex items-center gap-2 text-xs font-semibold cursor-pointer">
              <input id="adm-smtp-require-otp" type="checkbox" class="w-4 h-4 rounded text-primary focus:ring-primary"/>
              <span>Require Email OTP Activation</span>
            </label>
          </div>

          <div class="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-5 gap-3">
            <div class="lg:col-span-2">
              <label class="block text-[11px] font-semibold text-slate-600 uppercase tracking-wider mb-1">SMTP Host</label>
              <input id="adm-smtp-host" type="text" placeholder="smtp.gmail.com"
                     class="w-full px-3 py-2 rounded-xl bg-slate-50 border border-border-grid text-xs font-mono"/>
            </div>
            <div>
              <label class="block text-[11px] font-semibold text-slate-600 uppercase tracking-wider mb-1">Port</label>
              <input id="adm-smtp-port" type="number" value="587"
                     class="w-full px-3 py-2 rounded-xl bg-slate-50 border border-border-grid text-xs font-mono"/>
            </div>
            <div>
              <label class="block text-[11px] font-semibold text-slate-600 uppercase tracking-wider mb-1">SMTP Username</label>
              <input id="adm-smtp-user" type="text" placeholder="noreply@forestwheel.com"
                     class="w-full px-3 py-2 rounded-xl bg-slate-50 border border-border-grid text-xs font-mono"/>
            </div>
            <div>
              <label class="block text-[11px] font-semibold text-slate-600 uppercase tracking-wider mb-1">SMTP Password / App Key</label>
              <input id="adm-smtp-pass" type="password" placeholder="••••••••"
                     class="w-full px-3 py-2 rounded-xl bg-slate-50 border border-border-grid text-xs font-mono"/>
            </div>
          </div>
          <div class="grid grid-cols-1 sm:grid-cols-2 gap-3 items-end">
            <div>
              <label class="block text-[11px] font-semibold text-slate-600 uppercase tracking-wider mb-1">From Email Address</label>
              <input id="adm-smtp-from" type="email" placeholder="noreply@forestwheel.com"
                     class="w-full px-3 py-2 rounded-xl bg-slate-50 border border-border-grid text-xs font-mono"/>
            </div>
            <div class="flex items-center justify-end gap-3">
              <p id="adm-smtp-feedback" class="text-xs font-semibold hidden"></p>
              <button type="button" onclick="testAdminSmtp()"
                      class="px-4 py-2.5 rounded-xl bg-slate-100 hover:bg-slate-200 text-slate-800 text-xs font-semibold transition-all">
                Send Test Email
              </button>
              <button type="button" onclick="saveAdminSmtp()"
                      class="px-5 py-2.5 rounded-xl bg-primary hover:bg-primary-dark text-white text-xs font-semibold shadow-sm">
                Save SMTP &amp; OTP Settings
              </button>
            </div>
          </div>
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

  const ROLE_BADGES = {
    admin: 'bg-[#d8e2ff] text-primary',
    free: 'bg-slate-100 text-slate-700',
    standard: 'bg-sky-100 text-sky-800',
    pro: 'bg-amber-100 text-amber-800',
    advanced: 'bg-emerald-100 text-emerald-800'
  };

  function renderAdminUsers() {
    const q = (document.getElementById('adm-user-search')?.value || '').trim().toLowerCase();
    const list = (adminData.users || []).filter(u => !q || u.email.toLowerCase().includes(q));
    document.getElementById('adm-users-tbody').innerHTML = list.map(u => {
      const roleVal = u.role || (u.id === 1 ? 'admin' : 'free');
      const roleCls = ROLE_BADGES[roleVal] || ROLE_BADGES.free;
      const usedMo = Number(u.plates_used_month || 0);
      return `
      <tr>
        <td class="px-4 py-3 font-mono text-slate-500">#${u.id}</td>
        <td class="px-4 py-3 font-semibold">
          ${u.email}
          ${u.is_active === false ? '<span class="ml-1 px-1.5 py-0.5 rounded bg-amber-100 text-amber-800 text-[10px]">Pending OTP</span>' : ''}
        </td>
        <td class="px-4 py-3">
          <div class="flex items-center gap-2">
            <span class="px-2 py-0.5 rounded-full text-[10px] font-bold ${roleCls}">${u.role_label || roleVal}</span>
            <select onchange="updateAdminUserRole(${u.id}, this.value)" ${u.id === 1 ? 'disabled title="Primary Admin #1 cannot be downgraded"' : ''}
                    class="px-2 py-1 rounded-lg bg-slate-50 border border-border-grid text-[11px] font-semibold disabled:opacity-50">
              <option value="admin" ${roleVal === 'admin' ? 'selected' : ''}>Admin</option>
              <option value="free" ${roleVal === 'free' ? 'selected' : ''}>Free</option>
              <option value="standard" ${roleVal === 'standard' ? 'selected' : ''}>Standard</option>
              <option value="pro" ${roleVal === 'pro' ? 'selected' : ''}>Pro</option>
              <option value="advanced" ${roleVal === 'advanced' ? 'selected' : ''}>Advanced</option>
            </select>
            ${u.id !== 1 ? `<span class="text-[10px] text-slate-500 font-medium">${usedMo} mo</span>` : ''}
          </div>
        </td>
        <td class="px-4 py-3 uppercase text-[10px] font-bold">${u.auth_provider}</td>
        <td class="px-4 py-3">${u.cars_count}</td>
        <td class="px-4 py-3">${u.images_count}</td>
        <td class="px-4 py-3">${fmtBytes(u.storage_bytes)}</td>
        <td class="px-4 py-3">${u.active_sessions}</td>
        <td class="px-4 py-3 text-slate-500">${(u.last_login_at || '—').slice(0, 19).replace('T', ' ')}</td>
        <td class="px-4 py-3 text-right space-x-2">
          ${u.is_active === false ? `<button type="button" onclick="resendAdminUserOtp(${u.id})" class="text-amber-700 font-semibold hover:underline">Resend OTP</button>` : ''}
          ${u.is_active === false ? `<button type="button" onclick="activateAdminUser(${u.id})" class="text-emerald-700 font-semibold hover:underline">Activate</button>` : ''}
          ${u.id !== 1 ? `<button type="button" onclick="resetAdminUserUsage(${u.id}, '${u.email}')" class="text-slate-600 font-semibold hover:underline">Reset Usage</button>` : ''}
          <button type="button" onclick="revokeUserSessions(${u.id})" class="text-primary font-semibold hover:underline">Revoke Sessions</button>
          ${u.id !== 1 ? `<button type="button" onclick="deleteAdminUser(${u.id}, '${u.email}')" class="text-rose-600 font-semibold hover:underline">Delete</button>` : ''}
        </td>
      </tr>
    `;
    }).join('');
  }

  let vehicleViewMode = 'gallery';
  let selectedAdminVehicleKeys = new Set(); // "uid::car_id"

  function setVehicleViewMode(mode) {
    vehicleViewMode = mode === 'table' ? 'table' : 'gallery';
    const isGal = vehicleViewMode === 'gallery';
    document.getElementById('adm-vehicles-gallery').classList.toggle('hidden', !isGal);
    document.getElementById('adm-vehicles-table-wrap').classList.toggle('hidden', isGal);
    document.getElementById('adm-veh-view-gallery').className = isGal
      ? 'px-3 py-1 rounded-lg text-xs font-semibold bg-white text-primary shadow-2xs flex items-center gap-1'
      : 'px-3 py-1 rounded-lg text-xs font-medium text-slate-600 hover:text-slate-900 flex items-center gap-1';
    document.getElementById('adm-veh-view-table').className = !isGal
      ? 'px-3 py-1 rounded-lg text-xs font-semibold bg-white text-primary shadow-2xs flex items-center gap-1'
      : 'px-3 py-1 rounded-lg text-xs font-medium text-slate-600 hover:text-slate-900 flex items-center gap-1';
  }

  function updateAdminVehicleSelectionUI() {
    const n = selectedAdminVehicleKeys.size;
    const bulkBtn = document.getElementById('adm-btn-bulk-delete-veh');
    const lbl = document.getElementById('adm-lbl-bulk-delete');
    if (bulkBtn && lbl) {
      bulkBtn.classList.toggle('hidden', n === 0);
      lbl.textContent = `Bulk Delete (${n})`;
    }
  }

  function toggleAdminVehicleSelect(uid, carId) {
    const key = `${uid}::${carId}`;
    if (selectedAdminVehicleKeys.has(key)) selectedAdminVehicleKeys.delete(key);
    else selectedAdminVehicleKeys.add(key);
    updateAdminVehicleSelectionUI();
    renderAdminVehicles();
  }

  function toggleSelectAllAdminVehicles() {
    const list = getFilteredAdminVehicles();
    if (selectedAdminVehicleKeys.size >= list.length && list.length > 0) {
      selectedAdminVehicleKeys.clear();
    } else {
      list.forEach(v => selectedAdminVehicleKeys.add(`${v.user_id}::${v.car_id}`));
    }
    updateAdminVehicleSelectionUI();
    renderAdminVehicles();
  }

  function getFilteredAdminVehicles() {
    const q = (document.getElementById('adm-vehicle-search')?.value || '').trim().toLowerCase();
    return (adminData.vehicles || []).filter(v =>
      !q || v.plate_display.toLowerCase().includes(q) || v.car_model.toLowerCase().includes(q) || v.owner_email.toLowerCase().includes(q)
    );
  }

  function openAdminImagePreview(uid, carId, fname, plate) {
    const modal = document.getElementById('adm-image-preview-modal');
    document.getElementById('adm-preview-img').src = `/api/admin/media/${uid}/${encodeURIComponent(carId)}/${encodeURIComponent(fname)}?full=1`;
    document.getElementById('adm-preview-caption').textContent = `${plate} — ${fname}`;
    modal.classList.remove('hidden');
  }

  function closeAdminImagePreview() {
    document.getElementById('adm-image-preview-modal').classList.add('hidden');
  }

  function renderAdminVehicles() {
    const list = getFilteredAdminVehicles();
    updateAdminVehicleSelectionUI();

    // 1. Render Gallery View with small thumbnails
    const galEl = document.getElementById('adm-vehicles-gallery');
    if (galEl) {
      galEl.innerHTML = list.map(v => {
        const key = `${v.user_id}::${v.car_id}`;
        const checked = selectedAdminVehicleKeys.has(key);
        const thumbs = (v.preview_files || []).slice(0, 4).map(fn => `
          <button type="button" onclick="openAdminImagePreview(${v.user_id}, '${v.car_id}', '${fn}', '${v.plate_display}')"
                  class="aspect-[4/3] rounded-lg overflow-hidden bg-slate-100 border border-border-grid hover:ring-2 hover:ring-primary transition-all">
            <img src="/api/admin/media/${v.user_id}/${encodeURIComponent(v.car_id)}/${encodeURIComponent(fn)}"
                 alt="${fn}" class="w-full h-full object-cover" loading="lazy"/>
          </button>
        `).join('');

        return `
          <div class="rounded-2xl border ${checked ? 'border-primary ring-2 ring-primary/20 bg-[#f8f9ff]' : 'border-border-grid bg-white'} p-4 space-y-3 flex flex-col justify-between transition-all">
            <div class="space-y-2.5">
              <div class="flex items-start justify-between gap-2">
                <label class="flex items-center gap-2 cursor-pointer min-w-0">
                  <input type="checkbox" ${checked ? 'checked' : ''} onchange="toggleAdminVehicleSelect(${v.user_id}, '${v.car_id}')"
                         class="w-4 h-4 rounded text-primary focus:ring-primary"/>
                  <span class="px-2.5 py-0.5 rounded-lg bg-[#d8e2ff] text-primary font-bold text-xs uppercase truncate">${v.plate_display}</span>
                </label>
                <span class="px-2 py-0.5 rounded-full text-[10px] font-bold ${v.hidden ? 'bg-amber-100 text-amber-800' : 'bg-emerald-50 text-emerald-700'} shrink-0">
                  ${v.hidden ? 'Hidden' : 'Visible'}
                </span>
              </div>

              <div>
                <p class="text-xs font-bold text-[#0b1c30] truncate">${v.car_model || 'Vehicle Listing'}</p>
                <p class="text-[11px] text-slate-500 truncate">${v.owner_email} • ${fmtBytes(v.storage_bytes)}</p>
              </div>

              <div class="grid grid-cols-4 gap-1.5">
                ${thumbs || '<div class="col-span-4 py-4 text-center text-[11px] text-slate-400 bg-slate-50 rounded-lg">No generated thumbnails</div>'}
              </div>
            </div>

            <div class="pt-2.5 border-t border-border-grid flex items-center justify-between text-[11px]">
              <span class="text-slate-500 font-medium">${v.output_count} ready • ${v.review_count} review</span>
              <div class="flex items-center gap-2.5">
                <button type="button" onclick="toggleAdminVehicleVisibility(${v.user_id}, '${v.car_id}', ${!v.hidden})"
                        class="font-semibold ${v.hidden ? 'text-emerald-700' : 'text-amber-700'} hover:underline">
                  ${v.hidden ? 'View / Show' : 'Hide Post'}
                </button>
                <button type="button" onclick="deleteAdminVehicle(${v.user_id}, '${v.car_id}')"
                        class="font-semibold text-rose-600 hover:underline">
                  Delete
                </button>
              </div>
            </div>
          </div>
        `;
      }).join('') || '<p class="col-span-full py-8 text-center text-xs text-slate-500">No vehicles found.</p>';
    }

    // 2. Render Table View
    document.getElementById('adm-vehicles-tbody').innerHTML = list.map(v => {
      const key = `${v.user_id}::${v.car_id}`;
      const checked = selectedAdminVehicleKeys.has(key);
      return `
      <tr>
        <td class="px-3 py-3"><input type="checkbox" ${checked ? 'checked' : ''} onchange="toggleAdminVehicleSelect(${v.user_id}, '${v.car_id}')" class="w-4 h-4 rounded text-primary"/></td>
        <td class="px-4 py-3"><span class="px-2.5 py-1 rounded-lg bg-[#d8e2ff] text-primary font-bold uppercase">${v.plate_display}</span></td>
        <td class="px-4 py-3 font-semibold">${v.car_model || '—'}</td>
        <td class="px-4 py-3 text-slate-600">${v.owner_email}</td>
        <td class="px-4 py-3"><span class="px-2 py-0.5 rounded-full text-[10px] font-bold ${v.hidden ? 'bg-amber-100 text-amber-800' : 'bg-emerald-50 text-emerald-700'}">${v.hidden ? 'Hidden' : 'Visible'}</span></td>
        <td class="px-4 py-3 text-slate-600">${v.output_count} / ${v.review_count} / ${v.inbox_count}</td>
        <td class="px-4 py-3">${fmtBytes(v.storage_bytes)}</td>
        <td class="px-4 py-3 text-right space-x-2">
          <button type="button" onclick="toggleAdminVehicleVisibility(${v.user_id}, '${v.car_id}', ${!v.hidden})" class="font-semibold text-amber-700 hover:underline">${v.hidden ? 'Show' : 'Hide'}</button>
          <button type="button" onclick="deleteAdminVehicle(${v.user_id}, '${v.car_id}')" class="text-rose-600 font-semibold hover:underline">Delete</button>
        </td>
      </tr>
    `;
    }).join('') || '<tr><td colspan="8" class="px-4 py-6 text-center text-slate-500">No vehicles found.</td></tr>';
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

    const smtp = adminData.smtp_config || {};
    const hEl = document.getElementById('adm-smtp-host');
    if (hEl && smtp.smtp_host && !hEl.value) hEl.value = smtp.smtp_host;
    const pEl = document.getElementById('adm-smtp-port');
    if (pEl && smtp.smtp_port) pEl.value = smtp.smtp_port;
    const uEl = document.getElementById('adm-smtp-user');
    if (uEl && smtp.smtp_user && !uEl.value) uEl.value = smtp.smtp_user;
    const fEl = document.getElementById('adm-smtp-from');
    if (fEl && smtp.smtp_from_email && !fEl.value) fEl.value = smtp.smtp_from_email;
    const reqEl = document.getElementById('adm-smtp-require-otp');
    if (reqEl) reqEl.checked = Boolean(smtp.require_email_activation);
  }

  async function activateAdminUser(uid) {
    await fetch(`/api/admin/users/${uid}/activate`, { method: 'POST', credentials: 'same-origin' });
    await loadAdminDashboard();
  }

  async function resendAdminUserOtp(uid) {
    const fb = document.getElementById('adm-users-feedback');
    if (fb) {
      fb.textContent = 'Sending OTP email...';
      fb.className = 'text-xs font-semibold text-slate-600';
      fb.classList.remove('hidden');
    }
    const res = await fetch(`/api/admin/users/${uid}/resend-otp`, {
      method: 'POST',
      credentials: 'same-origin'
    });
    const data = await res.json().catch(() => ({}));
    if (fb) {
      fb.textContent = res.ok ? (data.message || 'OTP resent!') : (data.detail || 'Could not resend OTP.');
      fb.className = res.ok ? 'text-xs font-semibold text-emerald-700' : 'text-xs font-semibold text-rose-600';
      fb.classList.remove('hidden');
    }
    await loadAdminDashboard();
  }

  async function testAdminSmtp() {
    const fb = document.getElementById('adm-smtp-feedback');
    fb.textContent = 'Sending test email...';
    fb.className = 'text-xs font-semibold text-slate-600';
    fb.classList.remove('hidden');
    const payload = {
      smtp_host: document.getElementById('adm-smtp-host').value.trim(),
      smtp_port: Number(document.getElementById('adm-smtp-port').value || 587),
      smtp_user: document.getElementById('adm-smtp-user').value.trim(),
      smtp_password: document.getElementById('adm-smtp-pass').value.trim(),
      smtp_from_email: document.getElementById('adm-smtp-from').value.trim()
    };
    const res = await fetch('/api/admin/smtp-test', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      credentials: 'same-origin',
      body: JSON.stringify(payload)
    });
    const data = await res.json().catch(() => ({}));
    fb.textContent = res.ok ? (data.message || 'Test email sent!') : (data.detail || 'SMTP test failed.');
    fb.className = res.ok ? 'text-xs font-semibold text-emerald-700' : 'text-xs font-semibold text-rose-600';
    fb.classList.remove('hidden');
  }

  async function saveAdminSmtp() {
    const payload = {
      smtp_host: document.getElementById('adm-smtp-host').value.trim(),
      smtp_port: Number(document.getElementById('adm-smtp-port').value || 587),
      smtp_user: document.getElementById('adm-smtp-user').value.trim(),
      smtp_password: document.getElementById('adm-smtp-pass').value.trim(),
      smtp_from_email: document.getElementById('adm-smtp-from').value.trim(),
      require_email_activation: Boolean(document.getElementById('adm-smtp-require-otp').checked)
    };
    const res = await fetch('/api/admin/smtp-config', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      credentials: 'same-origin',
      body: JSON.stringify(payload)
    });
    const fb = document.getElementById('adm-smtp-feedback');
    fb.textContent = res.ok ? 'SMTP & Email OTP settings saved!' : 'Failed to save SMTP settings.';
    fb.className = res.ok ? 'text-xs font-semibold text-emerald-700' : 'text-xs font-semibold text-rose-600';
    fb.classList.remove('hidden');
    if (res.ok) await loadAdminDashboard();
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

  async function updateAdminUserRole(uid, newRole) {
    const res = await fetch(`/api/admin/users/${uid}/role`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      credentials: 'same-origin',
      body: JSON.stringify({ role: newRole })
    });
    if (!res.ok) {
      const data = await res.json().catch(() => ({}));
      alert(data.detail || 'Could not update user plan/role.');
    }
    await loadAdminDashboard();
  }

  async function resetAdminUserUsage(uid, email) {
    if (!confirm(`Reset monthly plate usage counter for ${email}?`)) return;
    const res = await fetch(`/api/admin/users/${uid}/reset-usage`, {
      method: 'POST',
      credentials: 'same-origin'
    });
    if (!res.ok) {
      const data = await res.json().catch(() => ({}));
      alert(data.detail || 'Could not reset monthly usage.');
    }
    await loadAdminDashboard();
  }

  async function toggleAdminVehicleVisibility(uid, carId, hidden) {
    await fetch(`/api/admin/cars/${uid}/${encodeURIComponent(carId)}/visibility`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      credentials: 'same-origin',
      body: JSON.stringify({ hidden })
    });
    await loadAdminDashboard();
  }

  async function bulkDeleteAdminVehicles() {
    const items = Array.from(selectedAdminVehicleKeys).map(k => {
      const [uid, cid] = k.split('::');
      return { user_id: Number(uid), car_id: cid };
    });
    if (items.length === 0) return;
    if (!confirm(`Bulk delete ${items.length} selected vehicle group(s)? This cannot be undone.`)) return;
    await fetch('/api/admin/cars/bulk-delete', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      credentials: 'same-origin',
      body: JSON.stringify({ items })
    });
    selectedAdminVehicleKeys.clear();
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
