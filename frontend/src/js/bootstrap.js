import './_tooltip.js';
import 'bootstrap/js/dist/dropdown';
import Toast from 'bootstrap/js/dist/toast';
import 'bootstrap/js/dist/dropdown';
import Offcanvas from 'bootstrap/js/dist/offcanvas';

window.Offcanvas = Offcanvas;

// Submenus without room for a flyout on their right open inline instead, like on mobile
document.addEventListener('shown.bs.dropdown', (event) => {
    // Popper positions the menu after this event fires
    requestAnimationFrame(() => {
        event.target.parentElement.querySelectorAll('.dropdown-submenu').forEach((submenu) => {
            submenu.classList.remove('dropdown-submenu-inline');
            const flyout = submenu.querySelector('.dropdown-submenu-content');
            // Offcanvas bodies scroll, so they clip the flyout at their own edge
            const container = submenu.closest('.offcanvas-body') ?? document.documentElement;
            submenu.classList.toggle('dropdown-submenu-inline',
                flyout.getBoundingClientRect().right > container.getBoundingClientRect().left + container.clientWidth);
        });
    });
});

function initiateToasts() {
    const toastElList = document.querySelectorAll('.toasty');
    const toastList = [...toastElList].map(toastEl => new Toast(toastEl));  // eslint-disable-line no-undef

    for (let i = 0; i < toastList.length; i++) {
        if (toastList[i].isShown() === false) {
            toastList[i].show();
            toastList[i]._element.addEventListener('hidden.bs.toast', (event) => {
                event.target.remove();
            });
        }
    }
}

document.addEventListener('DOMContentLoaded', initiateToasts, false);
document.addEventListener('htmx:afterSwap', initiateToasts, false);
initiateToasts();
