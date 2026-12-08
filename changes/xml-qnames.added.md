- `xml.attribute(element, namespace, local_name)` reads an attribute by namespace URI and local
  name, and `xml.resolve_qname(element, value)` resolves a qualified name in a value such as
  `xsi:type`, as Effect 4.2.1's `Xml.attribute` and `Xml.resolveQName`. Both need an element
  collected from events decoded with `namespaces="strict"`: such an `Element` now has
  `namespaces`, the bindings in scope at it, including those inherited from ancestors outside
  the collected tree. `namespaces` is left out of equality and `repr` until 0.8.0
  ([Effect-TS/effect#11406](https://github.com/Effect-TS/effect/pull/11406)).
