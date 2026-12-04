- **My trained voices**: training on a GTX 16 series card (such as the GTX 1660) no
  longer stops on its first step. These cards now train in full precision, and any
  other card whose sums go wrong is trained once more that way. If it still goes
  wrong, the card says so in plain words instead of "AssertionError".
