# Merge two fonts into one

Use one font file where you now need two, such as a Latin font for names and prices and a Japanese one
for the rest.

```sh
bin/cw run font.merge.combine latin.ttf --added japanese.ttf --name "Studio Mix" -o studio-mix.ttf
```

On Windows, use `bin\cw.cmd` instead of `bin/cw`.

The first font keeps all its characters, its style and its kerning. The second adds the ones the first
does not have. Put the font whose letters, digits and punctuation you want first.

The fonts can be TTF, OTF, WOFF or WOFF2, in any mix. The result is a TTF or OTF, like the first font.
For the web, convert it with `font.convert.web`. To add a third font, run the command again on the result.

## Making them look right together

| Setting | Default | What it changes |
| --- | --- | --- |
| `scale` | `100` | Size of the added characters in percent. Try 90 to 95 if the added letters look too large. |
| `replace` | empty | Characters to take from the added font although the first has them. Type them, or give codes such as `U+2018-201D`. |
| `weight` | `0` | Weight for variable fonts, such as `700`. With 0, a variable font that is added follows the weight of the first. |
| `line_height` | `tallest` | `tallest` makes room for both fonts. `first` keeps the line height of the first; tall letters may touch the line above. |
| `name` | both names | The family name in font menus. |

## Good to know

- Variable fonts come out with one fixed weight.
- One font can hold 65,535 glyphs, and a full Chinese, Japanese and Korean font nearly fills that. Keep only the characters you need first, with `font.subset.characters`.
- Fonts with colour letters or emoji are refused, because the colours would be lost.
- Check that both licences allow a merged font. Copyright and licence texts of both are kept inside the file. Some licences reserve the name of the font: the run says so if your name contains it.
