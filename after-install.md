**Finish Protocolis setup once**

With Node.js 24 or later, run this in your terminal for the default Hermes profile.

    cd ~/.hermes/plugins/protocolis
    npm run setup

If you skipped Node dependencies, run `npm ci` in that folder first. Setup shows the
license and asks for agreement before downloading browsers and any missing models.
For a custom profile, use its plugin directory. If you use a global `apc` instead,
run `apc --accept-terms` and `apc setup`.
