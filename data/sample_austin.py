"""
Real sample from Travis County (TX): one assessor parcel + five Austin permits,
all for 10803 Love Bird Cv. Stored as the non-empty cell values of each row
(parsers.py extracts the linkage fields by content, so blank-cell counts don't
matter).
"""

# Assessor parcel — non-empty cells, in order.
PARCEL_TOKENS = [
    "000017d8-50a2-45df-838d-f5196b15cf41", "29201218", "TX", "TRAVIS", "TRAVIS",
    "48453", "AUSTIN-ROUND ROCK, TX METROPOLITAN STATISTICAL AREA[email-send]",
    "12420", "Austin-Round Rock, TX", "12420", "NORTHWEST TRAVIS", "92857",
    "05000", "35000", "1", "1005", "143016", "2025",
    "01433602060000", "0", "143016",
    "10803 LOVE BIRD CV", "10803", "LOVE BIRD", "CV", "AUSTIN", "TX", "78730",
    "3521", "R061", "30.369534", "-97.863533", "0",
    "LOT 6 BLK G RIVER PLACE SEC 3", "RIVER PLACE SEC 3", "G", "6",
    "WALKER JOSEPH S", "JOSEPH", "S", "WALKER", "N",
    "WALKER VERONICA", "VERONICA", "WALKER", "Individual", "Individual",
    "TRAVIS", "48453", "10803 LOVE BIRD CV", "10803", "LOVE BIRD", "CV",
    "AUSTIN", "TX", "78730", "3521", "R061", "1",
    "2025", "868554", "417456", "451098", "0.48", "789425",
    "2025", "8P", "10678.40", "2026-03-16", "2026-03-16",
    "1997", "1997", "A1", "RESIDENTIAL",
    "2021-04-26", "0000092495", "961339728",
]

# Five permits — non-empty cells, in order.
PERMIT_TOKENS = [
    [
        "MP", "Mechanical Permit", "2010-040635 MP", "Residential", "Residential",
        "Change Out", "No", "10803 LOVE BIRD CV",
        "Change out HVAC to existing residence only.", "0143360206",
        "LOT 6 BLK G RIVER PLACE SEC 3", "2010/05/11", "2010/05/11", "TUESDAY",
        "2010", "2010", "No", "Permit Center", "Expired", "11/08/2010",
        "2010/11/07", "$6,342.00", "10803 LOVE BIRD CV", "AUSTIN", "TX", "78730",
        "10", "AUSTIN FULL PURPOSE", "10438491", "30.36952207", "-97.86355068",
        "(30.36952207, -97.86355068)", "Mechanical Contractor",
        "Capital One Enterprises", "Lewis Dalton", "609 RIVA RID", "78641", "No",
    ],
    [
        "PP", "Plumbing Permit", "1997-015129 PP", "Residential",
        "R- 101 Single Family Houses", "New", "No",
        "10803 Love Bird Cove                C .00000",
        "New Residence W/Att Garage & Decks", "0143360206",
        "LOT 6 BLK G RIVER PLACE SEC 3", "1997/02/21", "1997/02/21", "FRIDAY",
        "1997", "1997", "No", "Permit Center", "Final", "05/22/2007",
        "1998/04/27", "$200,000.00", "10803 LOVE BIRD CV", "AUSTIN", "TX",
        "78730", "10", "AUSTIN FULL PURPOSE", "3701856", "30.36952207",
        "-97.86355068", "No",
    ],
    [
        "MP", "Mechanical Permit", "1997-015129 MP", "Residential",
        "R- 101 Single Family Houses", "New", "No",
        "10803 Love Bird Cove                C .00000",
        "New Residence W/Att Garage & Decks", "0143360206",
        "LOT 6 BLK G RIVER PLACE SEC 3", "1997/02/21", "1997/02/21", "FRIDAY",
        "1997", "1997", "No", "Permit Center", "Final", "05/22/2007",
        "1998/04/27", "$200,000.00", "10803 LOVE BIRD CV", "AUSTIN", "TX",
        "78730", "10", "AUSTIN FULL PURPOSE", "3348766", "30.36952207",
        "-97.86355068", "No",
    ],
    [
        "EP", "Electrical Permit", "1997-015129 EP", "Residential",
        "R- 101 Single Family Houses", "New", "No",
        "10803 Love Bird Cove                C .00000",
        "New Residence W/Att Garage & Decks", "0143360206",
        "LOT 6 BLK G RIVER PLACE SEC 3", "1997/02/21", "1997/02/21", "FRIDAY",
        "1997", "1997", "No", "Permit Center", "Final", "05/22/2007",
        "1998/04/07", "$200,000.00", "10803 LOVE BIRD CV", "AUSTIN", "TX",
        "78730", "10", "AUSTIN FULL PURPOSE", "4257790", "30.36952207",
        "-97.86355068", "No",
    ],
    [
        "BP", "Building Permit", "1997-015129 BP", "Residential",
        "R- 101 Single Family Houses", "New", "No",
        "10803 Love Bird Cove                C .00000",
        "New Residence W/Att Garage & Decks", "0143360206",
        "LOT 6 BLK G RIVER PLACE SEC 3", "1997/02/21", "1997/02/21", "FRIDAY",
        "1997", "1997", "No", "Permit Center", "Final", "05/22/2007",
        "1998/06/22", "$200,000.00", "10803 LOVE BIRD CV", "AUSTIN", "TX",
        "78730", "10", "AUSTIN FULL PURPOSE", "644598", "30.36952207",
        "-97.86355068", "No",
    ],
]
