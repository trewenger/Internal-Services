/* Dark mode for the whole app.
 * Load right after the Tailwind CDN script, in <head>, so the saved theme applies before the page paints.
 * Tailwind's gray scale and the pastel shades (50-300) of each colour are pointed at CSS variables that
 * static/css/theme.css switches under html.dark, so existing classes need no dark: variants.
 * The choice is kept in this browser's localStorage and follows across tabs. */
(function () {
    var KEY = 'internal-services-theme';
    var root = document.documentElement;

    function saved() {
        try { return localStorage.getItem(KEY); } catch (e) { return null; }
    }
    function apply(theme) {
        root.classList.toggle('dark', theme === 'dark');
    }
    apply(saved());

    var colors = { gray: {} };
    [50, 100, 200, 300, 400, 500, 600, 700, 800, 900, 950].forEach(function (s) {
        colors.gray[s] = 'rgb(var(--c-gray-' + s + ') / <alpha-value>)';
    });
    ['red', 'orange', 'amber', 'yellow', 'green', 'emerald', 'sky', 'blue', 'indigo', 'purple'].forEach(function (c) {
        colors[c] = {};
        [50, 100, 200, 300].forEach(function (s) {
            colors[c][s] = 'rgb(var(--c-' + c + '-' + s + ') / <alpha-value>)';
        });
    });
    if (window.tailwind) {
        window.tailwind.config = { theme: { extend: { colors: colors } } };
    }

    window.toggleTheme = function () {
        var theme = root.classList.contains('dark') ? 'light' : 'dark';
        apply(theme);
        try { localStorage.setItem(KEY, theme); } catch (e) { /* private mode: this page only */ }
    };

    // Another tab changed the theme
    window.addEventListener('storage', function (e) {
        if (e.key === KEY) apply(e.newValue);
    });
})();
