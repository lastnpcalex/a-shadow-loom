"""Browser regressions for Tree Root icon, zero-resize subagent flag,
Tree-View-styled Branches/Trees/Leaves with separate pinned shelves, and Full Tree overhaul."""
import asyncio
import pytest
from exo.core import database as db
from tests.test_agent_activity_browser import activity_browser, open_conversation


async def test_subagent_flag_overlay_keeps_agents_pill_and_composer_fixed_width(activity_browser, monkeypatch):
    import server
    page, conv, user, assistant, runs = activity_browser
    await db.update_conversation_fields(conv["id"], permission_profile="strict")
    monkeypatch.setattr(server, "_pending_hook_permissions", {})
    await page.set_viewport_size({"width": 1440, "height": 900})
    await open_conversation(page, conv, assistant)
    await page.evaluate("switchView('chat')")
    await page.evaluate("() => document.fonts ? document.fonts.ready : Promise.resolve()")

    async def measure():
        return await page.evaluate("""() => {
            const box = sel => {
                const el = document.querySelector(sel);
                const r = el.getBoundingClientRect();
                return { x: r.x, y: r.y, width: r.width, height: r.height, right: r.right };
            };
            return {
                anchor: box('#agent-manager-anchor'),
                btn: box('#btn-agent-manager'),
                model: box('#cc-model-inline'),
                effort: box('#cc-effort-inline'),
                canvas: box('#btn-canvas-toggle'),
                composer: box('#input-area'),
            };
        }""")

    # 1. Start with 0 active agents
    await page.evaluate("""() => {
        State.agentRuns.forEach(r => { r.status = 'completed'; r._permissionPending = false; });
        renderAgentActivity();
    }""")
    await page.evaluate("() => clearAgentNotifications()")
    await page.wait_for_function("document.getElementById('agent-manager-count').classList.contains('hidden')")
    m_idle = await measure()

    # 2. Switch to 4 running agents
    await page.evaluate("""() => {
        State.agentRuns.forEach(r => { r.status = 'running'; r._permissionPending = false; });
        renderAgentActivity();
    }""")
    await page.wait_for_function("document.getElementById('agent-manager-count').textContent === '4'")
    m_running = await measure()

    # 3. Trigger real subagent approval flag
    request = asyncio.create_task(server.handle_cc_permission({
        "loom_conv_id": conv["id"], "agent_run_id": runs[0]["run_id"],
        "tool_name": "SensitiveRead", "tool_input": {"file_path": "fixture.txt"},
    }))
    try:
        await page.locator('#agent-dock-attention').wait_for(state='visible')
        m_approval = await measure()
        att_box = await page.locator('#agent-dock-attention').bounding_box()
        btn_box = m_approval["btn"]
        # Flag renders inside the Agents pill slot, never pushing siblings aside
        assert att_box["x"] >= btn_box["x"] - 1
        assert att_box["x"] + att_box["width"] <= btn_box["right"] + 1
        for label, sample in [("running", m_running), ("approval", m_approval)]:
            assert abs(sample["btn"]["width"] - m_idle["btn"]["width"]) < 0.5, (label, m_idle["btn"], sample["btn"])
            assert abs(sample["anchor"]["width"] - m_idle["anchor"]["width"]) < 0.5, (label, m_idle["anchor"], sample["anchor"])
            assert abs(sample["model"]["x"] - m_idle["model"]["x"]) < 0.5, (label, m_idle["model"], sample["model"])
            assert abs(sample["canvas"]["x"] - m_idle["canvas"]["x"]) < 0.5, (label, m_idle["canvas"], sample["canvas"])
            assert abs(sample["composer"]["width"] - m_idle["composer"]["width"]) < 0.5
        # Deny to clean up cleanly
        await page.locator('#subagent-attention-review').click()
        await page.locator('#subagent-attention-drawer [data-action="deny"]').first.click()
        await asyncio.wait_for(request, 5)
    finally:
        if not request.done():
            request.cancel()
        await asyncio.gather(request, return_exceptions=True)

    # 4. Paused worker (0 running) still keeps exact same width
    await page.evaluate("""() => {
        State.agentRuns.forEach((r, i) => { r.status = i === 0 ? 'paused' : 'completed'; r._permissionPending = false; });
        renderAgentActivity();
    }""")
    await page.locator('#agent-dock-attention').wait_for(state='visible')
    m_paused = await measure()
    assert abs(m_paused["btn"]["width"] - m_idle["btn"]["width"]) < 0.5
    assert abs(m_paused["model"]["x"] - m_idle["model"]["x"]) < 0.5

    # 5. Opening the Subagents panel keeps Mycelium, Refresh, and Close buttons non-overlapping
    await page.locator('#btn-agent-manager').click()
    await page.locator('#agent-manager-panel').wait_for(state='visible')
    header_boxes = await page.evaluate("""() => {
        const box = sel => {
            const el = document.querySelector(sel);
            if (!el) return null;
            const r = el.getBoundingClientRect();
            return { x: r.x, y: r.y, right: r.right, bottom: r.bottom, width: r.width };
        };
        return {
            mycelial: box('#agent-open-mycelial'),
            refresh: box('#agent-activity-refresh'),
            expand: box('#agent-pane-expand'),
            close: box('#agent-manager-close'),
        };
    }""")
    if header_boxes["mycelial"] and header_boxes["refresh"]:
        assert header_boxes["mycelial"]["right"] <= header_boxes["refresh"]["x"] + 1, header_boxes
    if header_boxes["refresh"] and header_boxes["expand"]:
        assert header_boxes["refresh"]["right"] <= header_boxes["expand"]["x"] + 1, header_boxes
    if header_boxes["expand"] and header_boxes["close"]:
        assert header_boxes["expand"]["right"] <= header_boxes["close"]["x"] + 1, header_boxes


async def test_branches_trees_leaves_separate_pinned_and_root_icon(activity_browser):
    page, conv, user, assistant, runs = activity_browser
    other_conv = await db.create_conversation("Second Tree", mode="codex")
    other_msg = await db.add_message(other_conv["id"], "user", "Leaf in another tree")
    await db.add_branch_pin(conv["id"], assistant["id"], "Pinned Main Branch")
    bm_here = await db.add_bookmark(conv["id"], assistant["id"], description="Current tree leaf")
    bm_other = await db.add_bookmark(other_conv["id"], other_msg["id"], description="Star me leaf")

    await page.set_viewport_size({"width": 1600, "height": 950})
    await open_conversation(page, conv, assistant)
    await page.evaluate("switchView('chat')")
    await page.evaluate("() => document.fonts ? document.fonts.ready : Promise.resolve()")

    # Tree root icon asset serves cleanly and appears in left sidebar & Tree View
    svg_resp = await page.request.get(f"{page.url.split('?')[0].rstrip('/')}/static/exoloom/tree-root.svg")
    assert svg_resp.status == 200
    assert "Loomian tree root" in await svg_resp.text()

    await page.evaluate("workspaceSetOpen('left', true, false); setWorkspaceLeftMode(false)")
    await page.locator('#workspace-branches .workspace-pinned-shelf').wait_for(state='visible')
    assert await page.locator('#workspace-branches .workspace-pinned-shelf').evaluate("el => getComputedStyle(el).position") != 'sticky'
    assert "Pinned Main Branch" in await page.locator('#workspace-branches .workspace-pinned-shelf').inner_text()
    assert await page.locator('#workspace-left-pill img').get_attribute('src') == '/static/exoloom/tree-root.svg'

    # Trees mode shows Pinned Trees shelf separately at top after pinning via UI
    await page.locator('#workspace-projects').click()
    await page.locator('#workspace-pin-tree').click()
    await page.locator('#workspace-conversations .workspace-pinned-shelf').wait_for(state='visible')
    assert await page.locator('#workspace-left-pill-label').text_content() == 'Trees'
    assert await page.locator('#workspace-conversations .workspace-pinned-shelf').evaluate("el => getComputedStyle(el).position") != 'sticky'

    # Docked Tree View uses tree-root.svg in header and root node
    await page.locator('#workspace-tree').click()
    await page.locator('#workspace-tree-pane').wait_for(state='visible')
    assert await page.locator('#workspace-tree-pane .branch-map-brand-icon').get_attribute('src') == '/static/exoloom/tree-root.svg'

    # Leaves: This tree at top, starred/pinned leaves under that, docked bottom inspector on preview
    await page.locator('#workspace-toggle-pins').click()
    await page.locator('#workspace-message-pins .leaves-this-tree-shelf').wait_for(state='visible')
    assert "Current tree leaf" in await page.locator('#workspace-message-pins .leaves-this-tree-shelf').inner_text()
    other_row = page.locator(f'#workspace-message-pins [data-leaf-pin-id="{bm_other["id"]}"]')
    await other_row.locator('.leaves-star-btn').click()
    await page.locator('#workspace-message-pins .leaves-pinned-shelf').wait_for(state='visible')
    assert "Star me leaf" in await page.locator('#workspace-message-pins .leaves-pinned-shelf').inner_text()

    # Order check: This tree sits above Pinned leaves
    this_box = await page.locator('#workspace-message-pins .leaves-this-tree-shelf').bounding_box()
    pinned_box = await page.locator('#workspace-message-pins .leaves-pinned-shelf').bounding_box()
    assert this_box["y"] < pinned_box["y"]

    # Clicking Preview opens the docked bottom inspector cleanly without overlapping header actions
    await page.locator(f'#workspace-message-pins [data-leaf-pin-id="{bm_here["id"]}"] .leaves-preview-btn').click()
    await page.locator('#workspace-message-pins .leaves-pane-inspector .message').wait_for(state='visible')
    inspector_overlap = await page.evaluate("""() => {
        const msg = document.querySelector('#workspace-message-pins .leaves-pane-inspector .message');
        const left = msg?.querySelector('.message-header-left')?.getBoundingClientRect();
        const actions = msg?.querySelector('.message-actions')?.getBoundingClientRect();
        if (!left || !actions) return false;
        return !(actions.top >= left.bottom - 1 || actions.left >= left.right - 1);
    }""")
    assert inspector_overlap is False


async def test_full_tree_view_compact_runs_inspector_jump_and_minimap(activity_browser):
    page, conv, user, assistant, runs = activity_browser
    # Build a chain of 6 messages (collapses 3 intermediates in Compact mode) + a fork + a pin
    prev = assistant["id"]
    mids = []
    for idx in range(4):
        m = await db.add_message(conv["id"], "user" if idx % 2 == 0 else "assistant", f"Linear step {idx}", parent_id=prev)
        mids.append(m)
        prev = m["id"]
    fork_a = await db.add_message(conv["id"], "assistant", "Fork option Alpha", parent_id=prev)
    long_beta = "Fork option Beta " + ("verifying clean word-boundary ellipsis formatting in full tree inspector " * 4)
    fork_b = await db.add_message(conv["id"], "assistant", long_beta, parent_id=prev)
    await db.add_branch_pin(conv["id"], fork_b["id"], "Beta Milestone")

    await page.set_viewport_size({"width": 1440, "height": 900})
    await open_conversation(page, conv, fork_a)
    await page.evaluate("switchView('tree'); renderTree();")

    # Toolbar fits on a single row at 1440px desktop width (no orphan search icon on row 2)
    await page.locator('#tree-nodes .tree-origin-root').wait_for(state='visible')
    toolbar_metrics = await page.evaluate("""() => {
        const bar = document.getElementById('tree-toolbar').getBoundingClientRect();
        const first = document.getElementById('btn-tree-last-branch').getBoundingClientRect();
        const search = document.getElementById('tree-search-btn').getBoundingClientRect();
        return { barHeight: bar.height, firstY: first.y, searchY: search.y };
    }""")
    assert toolbar_metrics["barHeight"] <= 56, toolbar_metrics
    assert abs(toolbar_metrics["searchY"] - toolbar_metrics["firstY"]) <= 2, toolbar_metrics

    # Loomian origin root + compact run pill + pin ribbon render over canvas
    assert await page.locator('#tree-nodes .tree-origin-icon').get_attribute('src') == '/static/exoloom/tree-root.svg'
    run_pill = page.locator('#tree-nodes .tree-run-pill').first
    await run_pill.wait_for(state='visible')
    assert "messages" in await run_pill.inner_text()
    assert await page.locator(f'#tree-nodes .tree-node-card[data-msg-id="{fork_b["id"]}"] .tree-node-pin-ribbon').inner_text() == "\u2605 Beta Milestone"

    # Clicking a run pill expands its collapsed messages inline
    await run_pill.click()
    await page.locator(f'#tree-nodes .tree-node-card[data-msg-id="{mids[1]["id"]}"]').wait_for(state='visible')

    # Toggle Compact -> All msgs works cleanly
    await page.locator('#tree-compact-toggle').click()
    assert await page.locator('#tree-compact-toggle').get_attribute('aria-pressed') == 'false'
    assert await page.locator('#tree-nodes .tree-run-pill').count() == 0

    # Single click inspects without leaving Full Tree; long excerpts end cleanly with an ellipsis
    await page.locator(f'#tree-nodes .tree-node-card[data-msg-id="{fork_b["id"]}"]').click()
    await page.locator('#tree-inspector').wait_for(state='visible')
    assert await page.evaluate("State.currentView") == "tree"
    excerpt_text = await page.locator('#tree-inspector .tree-inspector-excerpt').inner_text()
    assert "Fork option Beta" in excerpt_text
    assert excerpt_text.endswith("\u2026"), excerpt_text

    # Minimap and zoom readout respond cleanly
    await page.locator('#tree-minimap-canvas').wait_for(state='visible')
    zoom_before = await page.locator('#tree-zoom-readout').inner_text()
    await page.locator('#tree-zoom-in').click()
    assert await page.locator('#tree-zoom-readout').inner_text() != zoom_before

    # Pins & Threads dropdown lists pinned branch
    await page.locator('#tree-jump-btn').click()
    await page.locator('#tree-jump-menu').wait_for(state='visible')
    assert "Beta Milestone" in await page.locator('#tree-jump-menu').inner_text()

    # Open in chat jumps cleanly to the inspected branch
    await page.locator('#tree-inspector [data-inspector-action="open"]').click()
    await page.wait_for_function("State.currentView === 'chat'")
    assert await page.evaluate("State.loomCursor.leaf_message_id") == fork_b["id"]


async def test_many_pinned_trees_and_branches_never_block_unpinned_items(activity_browser):
    page, conv, user, assistant, runs = activity_browser
    # Seed 20 pinned trees + 6 unpinned trees in a folder, and 20 pinned branches + 6 unpinned branches
    for i in range(20):
        c = await db.create_conversation(f"Pinned Tree {i:02d}", mode="codex")
        await db.update_conversation_fields(c["id"], starred=1, folder="Active")
    unpinned_convs = []
    for i in range(6):
        c = await db.create_conversation(f"Unpinned Tree {i:02d}", mode="codex")
        await db.update_conversation_fields(c["id"], starred=0, folder="Unpinned Folder")
        unpinned_convs.append(c)

    for i in range(20):
        m = await db.add_message(conv["id"], "user", f"Pinned branch root {i:02d}")
        await db.add_branch_pin(conv["id"], m["id"], f"Pinned Branch {i:02d}")
    unpinned_msgs = []
    for i in range(6):
        m = await db.add_message(conv["id"], "user", f"Unpinned branch root {i:02d}")
        unpinned_msgs.append(m)

    await open_conversation(page, conv, assistant)
    await page.set_viewport_size({"width": 1280, "height": 720})
    await page.evaluate("async () => { State.conversations = await API.get('/api/conversations'); switchView('chat'); renderChatWorkspace(); }")

    # 1. Branches: 20 pinned branches must not cover or block Recents underneath
    await page.evaluate("workspaceSetOpen('left', true, false); setWorkspaceLeftMode(false)")
    shelf = page.locator('#workspace-branches .workspace-pinned-shelf')
    await shelf.wait_for(state='visible')
    shelf_box = await shelf.bounding_box()
    scroll_box = await page.locator('#workspace-left-scroll').bounding_box()
    assert shelf_box["height"] <= min(300, scroll_box["height"] * 0.55), (shelf_box, scroll_box)

    # Scroll to unpinned branch and verify it is actually hit-testable (not covered by pinned shelf!)
    target_branch = page.locator(f'#workspace-branches [data-leaf-id="{unpinned_msgs[-1]["id"]}"]')
    await target_branch.scroll_into_view_if_needed()
    hit_ok = await target_branch.evaluate("""el => {
        const r = el.getBoundingClientRect();
        const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
        return !!hit && (el === hit || el.contains(hit));
    }""")
    assert hit_ok is True, "Unpinned branch was obscured/blocked by the Pinned shelf!"

    # 2. Trees: 20 pinned trees must not cover or block other folders/trees underneath
    await page.locator('#workspace-projects').click()
    await page.evaluate("document.querySelectorAll('#workspace-conversations details').forEach(d => d.open = true)")
    tree_shelf = page.locator('#workspace-conversations .workspace-pinned-shelf')
    await tree_shelf.wait_for(state='visible')
    tree_shelf_box = await tree_shelf.bounding_box()
    assert tree_shelf_box["height"] <= min(300, scroll_box["height"] * 0.55), (tree_shelf_box, scroll_box)

    target_tree = page.locator(f'#workspace-conversations [data-conversation-id="{unpinned_convs[-1]["id"]}"] .workspace-item').last
    await target_tree.scroll_into_view_if_needed()
    tree_hit_ok = await target_tree.evaluate("""el => {
        const r = el.getBoundingClientRect();
        const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
        return !!hit && (el === hit || el.contains(hit));
    }""")
    assert tree_hit_ok is True, "Unpinned tree was obscured/blocked by the Pinned shelf!"


async def test_expander_icons_studio_colors_tree_geometries_and_responsive_ux(activity_browser):
    page, conv, user, assistant, runs = activity_browser
    # Seed a realistic branching tree + bookmark so Flow, Orbital, Leaves, and Studio theming are all exercised
    prev = assistant["id"]
    for i in range(6):
        m = await db.add_message(conv["id"], "user" if i % 2 == 0 else "assistant", f"Branching analysis turn {i}", parent_id=prev)
        prev = m["id"]
    fork_a = await db.add_message(conv["id"], "assistant", "Orbital fork alpha exploration with detailed architecture notes", parent_id=prev)
    fork_b = await db.add_message(conv["id"], "assistant", "Orbital fork beta exploration comparing compact spiral rings", parent_id=prev)
    await db.add_branch_pin(conv["id"], fork_b["id"], "Beta Orbital Pin")
    await db.add_bookmark(conv["id"], fork_a["id"], description="Very long saved leaf title that must ellipsize cleanly in mono font without overflowing")

    await page.set_viewport_size({"width": 1440, "height": 900})
    await open_conversation(page, conv, fork_a)
    await page.evaluate("switchView('chat');")

    # 1. Apply Studio Warm Amber + Mono font and verify zero purple/cyan bleed + single-row toolbar
    await page.evaluate("""() => {
        EXOAppearance.apply({
            ...EXOAppearance.snapshot(),
            theme: 'studio',
            font: 'mono',
            color: 'custom',
            customColor: '#f59e0b',
            baseColor: 'custom',
            customBaseColor: '#14110f',
            customSurfaceColor: '#1c1815',
            customBorders: true,
            borderColor: '#5c4a38',
            ambience: 'braille',
            surface: 'glass',
            highlight: 'vivid',
        });
    }""")
    await page.evaluate("() => document.fonts ? document.fonts.ready : Promise.resolve()")

    studio_audit = await page.evaluate("""() => {
        const snap = EXOAppearance.snapshot();
        const btns = [...document.querySelectorAll('#chat-workspace-toolbar button')]
            .filter(b => getComputedStyle(b).display !== 'none' && !b.classList.contains('hidden'));
        const ys = btns.map(b => Math.round(b.getBoundingClientRect().y));
        const iconsOk = btns.every(b => !!b.querySelector('svg.ws-nav-icon'));
        const notifBg = getComputedStyle(document.getElementById('notif-dropdown')).backgroundColor;
        const adminColor = getComputedStyle(document.getElementById('settings-admin-link')).color;
        const originMask = getComputedStyle(document.querySelector('#workspace-left-pill .workspace-brand-icon')).maskImage
            || getComputedStyle(document.querySelector('#workspace-left-pill .workspace-brand-icon')).webkitMaskImage;
        return {
            controlColor: snap.controlColor,
            brailleSolidColor: snap.brailleSolidColor,
            surfaceTone: snap.surfaceTone,
            toolbarRowSpan: Math.max(...ys) - Math.min(...ys),
            iconsOk,
            notifBg,
            adminColor,
            originMask,
        };
    }""")
    assert studio_audit["iconsOk"] is True
    assert studio_audit["toolbarRowSpan"] <= 4, f"Toolbar wrapped onto 2 rows in mono at 1440px: {studio_audit}"
    assert studio_audit["controlColor"] != "#180e2c", studio_audit
    assert studio_audit["brailleSolidColor"] == "#f59e0b", studio_audit
    assert studio_audit["surfaceTone"] == "custom", studio_audit
    assert "5, 5, 15" not in studio_audit["notifBg"], studio_audit
    assert "245, 158, 11" in studio_audit["adminColor"], studio_audit
    assert "tree-root.svg" in (studio_audit["originMask"] or ""), studio_audit

    # 2. Leaves sidebar: exact 'Leaves' h3 contract + zero horizontal overflow in mono font
    await page.locator('#workspace-toggle-pins').click()
    await page.locator('#workspace-message-pins .workspace-item').first.wait_for(state='visible')
    leaves_audit = await page.evaluate("""() => {
        const h3 = document.querySelector('#workspace-message-pins h3')?.innerText;
        const overflows = [...document.querySelectorAll('#workspace-message-pins .workspace-item')]
            .map(el => ({ sw: el.scrollWidth, cw: el.clientWidth }));
        return { h3, overflows };
    }""")
    assert leaves_audit["h3"] == "Leaves", leaves_audit
    assert all(o["sw"] <= o["cw"] + 2 for o in leaves_audit["overflows"]), leaves_audit

    # 3. Full Tree View: switch Flow -> Orbital -> auto-fits cleanly at readable zoom (no 10-15% slivers)
    await page.evaluate("switchView('tree'); renderTree();")
    await page.locator('#tree-nodes .tree-origin-root').wait_for(state='visible')
    await page.locator('#tree-layout-toggle').click()
    await page.locator('#tree-layout-menu [data-tree-layout="radial"]').click()
    await page.wait_for_function("() => TREE.layoutMode === 'radial'")
    await page.wait_for_timeout(150)
    orbital_metrics = await page.evaluate("""() => ({
        zoom: TREE.zoom,
        layoutMode: TREE.layoutMode,
        btnText: document.getElementById('tree-layout-toggle').textContent,
    })""")
    assert orbital_metrics["layoutMode"] == "radial"
    assert "Orbital" in orbital_metrics["btnText"]
    assert orbital_metrics["zoom"] >= 0.40, f"Orbital auto-fit zoomed out too far: {orbital_metrics}"

    # 4. Compact 360x640 mobile: layout dropdown stays clamped inside viewport
    await page.set_viewport_size({"width": 360, "height": 640})
    await page.locator('#tree-layout-toggle').click()
    await page.locator('#tree-layout-menu').wait_for(state='visible')
    menu_rect = await page.locator('#tree-layout-menu').bounding_box()
    assert menu_rect["x"] >= 0 and (menu_rect["x"] + menu_rect["width"]) <= 360.5, menu_rect
    await page.keyboard.press("Escape")

    # 5. Landscape phone 844x390: composer never overflows off-screen and Send button stays reachable
    await page.evaluate("document.documentElement.classList.add('true-mobile'); switchView('chat');")
    await page.set_viewport_size({"width": 844, "height": 390})
    await page.wait_for_timeout(150)
    landscape_audit = await page.evaluate("""() => {
        const area = document.getElementById('input-area');
        const send = document.getElementById('btn-send').getBoundingClientRect();
        return {
            scrollW: area.scrollWidth,
            clientW: area.clientWidth,
            sendRight: send.right,
            sendWidth: send.width,
        };
    }""")
    assert landscape_audit["scrollW"] <= landscape_audit["clientW"] + 2, landscape_audit
    assert landscape_audit["sendWidth"] > 0 and landscape_audit["sendRight"] <= 844.5, landscape_audit

    # 6. Forest/Home section header alignment (Characters aligns with Trees on the left, not centered)
    await page.evaluate("document.documentElement.classList.remove('true-mobile'); switchView('home');")
    await page.set_viewport_size({"width": 1440, "height": 900})
    await page.wait_for_timeout(150)
    home_align = await page.evaluate("""() => {
        const labels = [...document.querySelectorAll('#view-home .home-section-label')]
            .filter(el => getComputedStyle(el.closest('.home-section')).display !== 'none')
            .map(el => ({ text: el.textContent.trim(), x: Math.round(el.getBoundingClientRect().x) }));
        return labels;
    }""")
    if len(home_align) >= 2:
        assert abs(home_align[0]["x"] - home_align[1]["x"]) <= 36, home_align


async def test_orbital_default_and_large_workspace_focus_scaling(activity_browser):
    page, conv, user, assistant, runs = activity_browser
    # Seed a large multi-thread workspace (60 threads, 10 pinned, + an active forked thread)
    seeded_roots = []
    for t in range(58):
        r = await db.add_message(conv["id"], "user", f"Historical thread {t:02d} design question")
        a = await db.add_message(conv["id"], "assistant", f"Historical thread {t:02d} answer", parent_id=r["id"])
        seeded_roots.append((r["id"], a["id"]))
        if t < 10:
            await db.add_branch_pin(conv["id"], a["id"], f"Pinned Spec {t:02d}")
    # Active thread with a fork + multi-msg side branch for per-fork coarse-graining
    prev = assistant["id"]
    for i in range(6):
        m = await db.add_message(conv["id"], "user" if i % 2 == 0 else "assistant", f"Current active step {i}", parent_id=prev)
        prev = m["id"]
    fork_id = prev
    sib1 = await db.add_message(conv["id"], "assistant", "Current sibling exploration 1", parent_id=fork_id)
    sib2 = await db.add_message(conv["id"], "user", "Current sibling exploration 2", parent_id=sib1["id"])
    await db.add_message(conv["id"], "assistant", "Current sibling exploration 3", parent_id=sib2["id"])
    # Add active_leaf last so it becomes the live conversation tip while sib1->sib2->sib3 is an off-path side branch
    active_leaf = await db.add_message(conv["id"], "assistant", "Current active branch leaf", parent_id=fork_id)

    await page.set_viewport_size({"width": 1440, "height": 900})
    await open_conversation(page, conv, active_leaf)
    await page.evaluate("switchView('tree'); renderTree();")
    await page.locator('#tree-nodes .tree-origin-root').wait_for(state='visible')
    await page.wait_for_timeout(250)

    open_state = await page.evaluate("""() => {
        const cards = [...document.querySelectorAll('#tree-nodes .tree-node-card')];
        let overlaps = 0;
        const rects = cards.map(el => el.getBoundingClientRect());
        for (let i = 0; i < rects.length; i++) {
            for (let j = i + 1; j < rects.length; j++) {
                const a = rects[i], b = rects[j];
                if (a.left < b.right - 2 && a.right > b.left + 2 && a.top < b.bottom - 2 && a.bottom > b.top + 2) overlaps++;
            }
        }
        return {
            layoutMode: TREE.layoutMode,
            isGalaxy: !!TREE._galaxy?.isGalaxy,
            starCount: TREE._galaxy?.stars?.length || 0,
            zoom: TREE.zoom,
            cardCount: cards.length,
            capsuleCount: document.querySelectorAll('#tree-nodes .tree-thread-capsule').length,
            galaxyBtnVisible: !document.getElementById('tree-galaxy-btn').classList.contains('hidden'),
            grainBtnVisible: !document.getElementById('tree-grain-toggle').classList.contains('hidden'),
            canvasW: document.getElementById('tree-galaxy-canvas')?.width || 0,
            overlaps,
        };
    }""")
    assert open_state["layoutMode"] == "radial", open_state
    assert open_state["isGalaxy"] is True, open_state
    assert open_state["starCount"] >= 59, open_state
    assert open_state["galaxyBtnVisible"] is True, open_state
    assert open_state["grainBtnVisible"] is True, open_state
    assert open_state["canvasW"] > 0, open_state
    assert open_state["capsuleCount"] == 0, "Semantic-zoom galaxy must not render folder-like thread capsules"
    assert open_state["cardCount"] <= 20, f"Only active thread should bloom into DOM cards, got {open_state}"
    assert open_state["zoom"] >= 0.44, f"Opening active canopy zoomed out too far: {open_state}"
    assert open_state["overlaps"] == 0, f"Overlapping cards in active bloomed Orbital canopy: {open_state}"

    # 1. Per-fork manual coarse-graining (⊟ folds downstream branches into one clickable stub; clicking restores)
    grain_btn = page.locator(f'#tree-nodes .tree-node-card[data-msg-id="{fork_id}"] .tree-node-grain-btn')
    await grain_btn.wait_for(state='visible')
    await grain_btn.click()
    manual_stub = page.locator('#tree-nodes .tree-branch-stub.is-manual-coarse')
    await manual_stub.wait_for(state='visible')
    assert "2 branches" in await manual_stub.inner_text()
    assert await page.locator(f'#tree-nodes .tree-node-card[data-msg-id="{active_leaf["id"]}"]').count() == 0
    await manual_stub.click()
    await page.locator(f'#tree-nodes .tree-node-card[data-msg-id="{active_leaf["id"]}"]').wait_for(state='visible')

    # 2. Click ✦ Galaxy -> zooms out smoothly to Galaxy LOD with ZERO message DOM cards on #tree-nodes
    await page.locator('#tree-galaxy-btn').click()
    await page.wait_for_function("() => TREE._activeLod === 'galaxy'")
    await page.wait_for_timeout(150)
    galaxy_state = await page.evaluate("""() => ({
        lod: TREE._activeLod,
        zoom: TREE.zoom,
        msgCards: document.querySelectorAll('#tree-nodes .tree-node-card:not(.hidden)').length,
        lodBadge: document.getElementById('tree-lod-badge')?.textContent || '',
    })""")
    assert galaxy_state["lod"] == "galaxy", galaxy_state
    assert galaxy_state["zoom"] < 0.34, galaxy_state
    assert galaxy_state["msgCards"] == 0, f"Galaxy LOD must render 0 DOM cards (all stars on <canvas>): {galaxy_state}"
    assert "Galaxy" in galaxy_state["lodBadge"], galaxy_state

    # 3. Clicking/flying to a non-active galaxy star blooms that star on demand at its orbital coordinates
    target_root_id = seeded_roots[3][0]
    await page.evaluate(f"flyToGalaxyStar({target_root_id}, {{ immediate: true }})")
    await page.locator(f'#tree-nodes .tree-node-card[data-msg-id="{target_root_id}"]').wait_for(state='visible')
    assert await page.evaluate("() => TREE._activeLod !== 'galaxy'")

    # 4. Grain selector switches cleanly between Coarse (Skeleton), Balanced (Compact), and Fine (All)
    await page.locator('#tree-here-btn').click()
    await page.locator(f'#tree-nodes .tree-node-card[data-msg-id="{active_leaf["id"]}"]').wait_for(state='visible')
    await page.locator('#tree-grain-toggle').click()
    await page.locator('#tree-grain-menu [data-tree-grain="skeleton"]').click()
    await page.wait_for_function("() => TREE.grainMode === 'skeleton' && TREE._activeLod === 'skeleton'")
    await page.locator('#tree-nodes .tree-branch-stub').first.wait_for(state='visible')

    await page.locator('#tree-grain-toggle').click()
    await page.locator('#tree-grain-menu [data-tree-grain="fine"]').click()
    await page.wait_for_function("() => TREE.grainMode === 'fine' && TREE._activeLod === 'fine'")
    await page.wait_for_function("() => document.querySelectorAll('#tree-nodes .tree-branch-stub').length === 0")

    # 5. Pins & Threads live filter still works across all 59 threads
    await page.locator('#tree-jump-btn').click()
    filter_input = page.locator('#tree-jump-menu .tree-jump-filter')
    await filter_input.wait_for(state='visible')
    await filter_input.fill("thread 42")
    await page.wait_for_function("() => document.querySelector('#tree-jump-menu .tree-jump-body').textContent.includes('thread 42')")



