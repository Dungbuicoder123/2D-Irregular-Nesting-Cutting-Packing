/* assets/viewer.js - Điều khiển khung xem SVG tương tác bằng JS thuần (100% offline) */
(function () {
    const svg = document.getElementById('nestingSvg');
    const stage = document.getElementById('svgStage');
    const zoomRange = document.getElementById('zoomRange');
    const zoomLabel = document.getElementById('zoomLabel');
    const btnZoomOut = document.getElementById('btnZoomOut');
    const btnZoomIn = document.getElementById('btnZoomIn');
    const btnZoomReset = document.getElementById('btnZoomReset');
    const colorToggle = document.getElementById('liveColorMode');
    const setFilter = document.getElementById('setFilter');
    const tooltip = document.getElementById('svgTooltip');

    if (!svg || !stage) return;

    const baseWidth = parseFloat(svg.getAttribute('width')) || 1266;
    const baseHeight = parseFloat(svg.getAttribute('height')) || 352;

    function applyZoom(pct) {
        const clamped = Math.max(50, Math.min(300, Math.round(pct)));
        if (zoomRange) zoomRange.value = clamped;
        if (zoomLabel) zoomLabel.textContent = clamped + '%';
        const factor = clamped / 100;
        svg.style.width = (baseWidth * factor) + 'px';
        svg.style.height = (baseHeight * factor) + 'px';
    }

    if (zoomRange) {
        zoomRange.addEventListener('input', () => applyZoom(parseInt(zoomRange.value, 10)));
    }
    if (btnZoomOut) {
        btnZoomOut.addEventListener('click', () => applyZoom((parseInt(zoomRange.value, 10) || 100) - 25));
    }
    if (btnZoomIn) {
        btnZoomIn.addEventListener('click', () => applyZoom((parseInt(zoomRange.value, 10) || 100) + 25));
    }
    if (btnZoomReset) {
        btnZoomReset.addEventListener('click', () => applyZoom(100));
    }

    // Đổi chế độ tô màu live (piece_id / set_id)
    if (colorToggle) {
        colorToggle.addEventListener('change', () => {
            const mode = colorToggle.value;
            const shapes = svg.querySelectorAll('.piece-shape');
            shapes.forEach((el) => {
                const col = mode === 'set_id' ? el.getAttribute('data-col-set') : el.getAttribute('data-col-piece');
                if (col) el.setAttribute('fill', col);
            });
        });
    }

    // Lọc / làm nổi bật theo set_id
    function highlightSet(selectedSid) {
        const shapes = svg.querySelectorAll('.piece-shape');
        shapes.forEach((el) => {
            if (!selectedSid || selectedSid === 'all') {
                el.classList.remove('dimmed');
            } else {
                const sid = el.getAttribute('data-set-id');
                if (sid === String(selectedSid)) {
                    el.classList.remove('dimmed');
                } else {
                    el.classList.add('dimmed');
                }
            }
        });
    }

    if (setFilter) {
        setFilter.addEventListener('change', () => highlightSet(setFilter.value));
    }

    // Cho phép click dòng trong bảng set_id để highlight trực tiếp trên SVG
    document.querySelectorAll('[data-highlight-set]').forEach((btn) => {
        btn.addEventListener('click', () => {
            const sid = btn.getAttribute('data-highlight-set');
            if (setFilter) setFilter.value = sid;
            highlightSet(sid);
            svg.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
        });
    });

    // Tooltip khi rê chuột lên từng mảnh
    if (tooltip) {
        const shapes = svg.querySelectorAll('.piece-shape');
        shapes.forEach((el) => {
            el.addEventListener('mouseenter', () => {
                const sid = el.getAttribute('data-set-id') || '?';
                const pid = el.getAttribute('data-piece-id') || '?';
                const coords = el.getAttribute('data-coords') || '';
                const viol = el.getAttribute('data-violation') || '';

                let html = `<div><strong>set_id:</strong> #${escapeHtml(sid)} &nbsp;|&nbsp; <strong>piece_id:</strong> ${escapeHtml(pid)}</div>`;
                if (coords) {
                    html += `<div style="color:#cbd5e1;margin-top:2px;">${escapeHtml(coords)}</div>`;
                }
                if (viol) {
                    html += `<div class="tt-viol">&#9888; VI PHẠM: ${escapeHtml(viol)}</div>`;
                }
                tooltip.innerHTML = html;
                tooltip.style.display = 'block';
            });

            el.addEventListener('mousemove', (ev) => {
                const pad = 14;
                let left = ev.clientX + pad;
                let top = ev.clientY + pad;
                const rect = tooltip.getBoundingClientRect();
                if (left + rect.width > window.innerWidth - 10) {
                    left = ev.clientX - rect.width - pad;
                }
                if (top + rect.height > window.innerHeight - 10) {
                    top = ev.clientY - rect.height - pad;
                }
                tooltip.style.left = Math.max(8, left) + 'px';
                tooltip.style.top = Math.max(8, top) + 'px';
            });

            el.addEventListener('mouseleave', () => {
                tooltip.style.display = 'none';
            });
        });
    }

    function escapeHtml(str) {
        return String(str)
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;');
    }

    applyZoom(100);
})();
