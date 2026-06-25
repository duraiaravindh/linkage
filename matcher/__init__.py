"""
Universal Permit <-> Parcel matching platform.

Match ANY permit source against ANY parcel source through one confidence-ordered
cascade. See docs/12_universal_matcher_architecture.md.

Quick start:
    from matcher.final_linkage import final_linkage
    from matcher.source_adapters.tabs import TabsSource
    from matcher.source_adapters.tcad_parcels import TcadParcelSource

    result = final_linkage(
        TabsSource("input/tabs.csv", county="Travis"),
        TcadParcelSource(),
    )
"""
