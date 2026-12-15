window.__ModuleLoader__.load({
  id: '@local/dsh-sidebar-menu',
  factory(require) {
    const { createElement } = require('react');
    const panelSlot = 'sidebar.panellist';
    const tabSlot = 'sidebar.right.pane.tab';
    const order = new Map([['plugins', 0], ['skill-explorer', 10], ['agents', 20], ['task-board', 30], ['schedules', 40]]);
    const labels = new Map([['skill-explorer', 'skills'], ['task-board', 'tasks'], ['schedules', 'automations']]);
    // The stock sidebar has no option for hiding only its overflow. Hide its
    // launcher and companion unpin controls, without affecting other More menus.
    // The LiangShen lever is matched by its own stable attributes, so upgrading that plugin cannot bring it back.
    const css = 'nav[class*="_panelList"] > [class*="_moreAnchor"], nav[class*="_panelList"] [class*="_panelUnpin"], [data-dsh-plugin="liangshen"][data-dsh-part="lever"] { display: none !important; }';
    function SidebarStyle() {
      return createElement('style', null, css);
    }
    return {
      inject: ['slots', 'locale'],
      apply(ctx) {
        ctx.effect(() => ctx.locale.register('localSidebarMenu', {
          zh: { skills: '技能', tasks: '任务', automations: '自动化' },
          en: { skills: 'Skills', tasks: 'Tasks', automations: 'Automations' },
        }));
        const t = ctx.locale.bind('localSidebarMenu');
        const slots = ctx.slots;
        slots.inject('shell.overlay', () => slots.register({ name: 'shell.overlay', id: 'local-sidebar-menu-style' }, SidebarStyle));
        slots.inject(panelSlot, function* () {
          const overrides = new Map();
          const reconcile = () => {
            const originals = new Map();
            for (const entry of slots.entries(panelSlot)) {
              const { id, priority } = entry.options;
              if (order.has(id) && priority !== -50 && !originals.has(id)) originals.set(id, entry);
            }
            for (const [id, override] of overrides) {
              if (originals.get(id) === override.original) continue;
              overrides.delete(id);
              override.dispose();
            }
            for (const [id, original] of originals) {
              if (overrides.has(id)) continue;
              const dispose = slots.register({
                ...original.options,
                name: panelSlot, id, priority: -50, order: order.get(id),
                label: labels.has(id) ? () => t(labels.get(id)) : original.options.label,
                ...(original.locale ? { locale: original.locale } : {}),
                ...(original.inject ? { inject: original.inject } : {}),
              }, original.component);
              overrides.set(id, { original, dispose });
            }
          };
          reconcile();
          yield () => { for (const { dispose } of overrides.values()) dispose(); overrides.clear(); };
          yield slots.subscribe(panelSlot, reconcile);
        });
        // The stock comparison tabs (turn review, Forge changes) seed every new tab as
        // side by side and offer no setting for it. Both name that choice `split`, seed it
        // in `navigated` and switch it with `toggledSplit`, so a tab turns into one column
        // on the navigation that seeds it; later navigations and the toggle are untouched.
        const oneColumn = (navigated) => (draft, tabId, ...rest) => {
          const fresh = draft.byTab[tabId] === undefined;
          navigated(draft, tabId, ...rest);
          if (fresh && draft.byTab[tabId] !== undefined) draft.byTab[tabId].split = false;
        };
        slots.inject(tabSlot, function* () {
          const patched = new Map();
          const reconcile = () => {
            for (const entry of slots.entries(tabSlot)) {
              const handle = entry.store;
              const actions = handle?.spec?.actions;
              if (patched.has(handle) || typeof actions?.navigated !== 'function' || typeof actions.toggledSplit !== 'function') continue;
              const navigated = actions.navigated;
              if (!Reflect.set(actions, 'navigated', oneColumn(navigated))) continue;
              patched.set(handle, { actions, navigated });
            }
          };
          reconcile();
          yield () => { for (const { actions, navigated } of patched.values()) Reflect.set(actions, 'navigated', navigated); patched.clear(); };
          yield slots.subscribe(tabSlot, reconcile);
        });
      },
    };
  },
});
