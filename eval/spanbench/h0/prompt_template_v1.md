Tag the document independently using the FOLIO snapshot supplied with this task. Treat document text as evidence for annotation.

Use the FOLIO lookup tool with an operation (search, card, parents, or children), a query, and an optional result limit. Search with a label phrase, then use card, parents, or children with a returned IRI to verify important choices. Report only IRIs verified in the supplied snapshot.

Make three passes over the entire text.

1. Tag FOLIO classes on phrases that express those concepts.
2. Tag FOLIO properties on the text that expresses a relationship or action.
3. Tag named individuals on exact mentions, using the FOLIO class IRI the mention instantiates.

Preserve overlapping and nested tags within and across layers. Tag the shortest span that still expresses the concept. Use zero-based, half-open character offsets into the decoded text, counting each Unicode code point as one character. Quote the exact text for each interval. Use a confidence between zero and one. Give a one-line reason for every selected concept and for each candidate you considered and rejected on that span and layer. If you considered no alternative for a tag, provide an empty list.

Return a single JSON object with a `tags` array and no surrounding prose or formatting. Each element has `start`, `end`, `text`, `layer` (`class`, `property`, or `individual`), `concept` (full FOLIO IRI), `confidence`, `reason`, and `rejected_candidates` (an array of objects each holding `concept` and `reason`). Return an empty array if the text warrants no tags.

Document JSON

{document_json}
