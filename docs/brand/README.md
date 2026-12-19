# EncodAurex brand kit

![The EncodAurex logo on ink and ivory, the square icon and the five project colors.](identity.svg)

**EncodAurex** is written as one word, with a capital E and A. The project line
is **Digital music. Analog tape.**

The three stripes suggest the strokes of an E in motion. The two holes are the
cassette hubs. Keep both holes open at every size and keep the stripe order
coral, amber, mint from top to bottom.

## Pick an asset

| Use | Artwork |
| --- | --- |
| Header on ink | [Full logo](logo-on-dark.svg) or [cassette mark](mark-on-dark.svg) |
| Header on ivory | [Full logo](logo-on-light.svg) or [cassette mark](mark-on-light.svg) |
| Single-color print or PCB | [Ink logo](logo-mono.svg) |
| Browser tab | [Compact favicon](favicon.svg) |
| Home screen | [180 px](apple-touch-icon.png) and [512 px](icon-512.png) |
| Project page | [README banner](../img/banner.svg) |
| Link preview | [1200 x 630 social card](share.png) |
| Website styling | [CSS tokens](tokens.css) |

The SVG lettering is drawn in paths. No font download is required. Leave at
least half the cassette height clear around the logo. Use the full logo from
200 CSS pixels wide, the cassette mark from 64 pixels and the compact icon
below that. The icon has shorter stripes and larger hub openings for small sizes.

## Color and type

| Color | Hex | Role |
| --- | --- | --- |
| Ink | `#10212A` | Dark surface and text on light backgrounds |
| Ivory | `#FFF5DF` | Light surface and text on ink |
| Coral | `#EF6147` | Record accent and right channel |
| Amber | `#FFB24C` | Highlights and playback controls |
| Mint | `#69D2BE` | Links on ink and left channel |

Pair ink with ivory for body copy. Use ink lettering on colored controls.
Underline links and label channels **L** and **R** so color is optional.
Set headlines in bold Arial or Helvetica, body copy in regular sans serif
and measurements in a system monospace face. Preserve the wordmark artwork.

## Website handoff

For a header that follows the device color scheme, copy the assets to
`/brand/` and load `tokens.css`. If the site has a manual theme switch,
select the logo for the actual header background.

```html
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="/brand/logo-on-dark.svg">
  <img src="/brand/logo-on-light.svg" width="297" height="26" alt="EncodAurex">
</picture>
```

Use the square icon for tabs and home screens. The social card includes the
name and project line, so it can stand alone when a link is shared.

## Writing about the project

Start with something a listener can picture, then explain the measurement
that would prove it. Label proposed rates, worked examples and measured
results separately. The traces in the banner illustrate two modem signals.

[Project overview](../../README.md) / [Bench plan](../VALIDATION.md)
