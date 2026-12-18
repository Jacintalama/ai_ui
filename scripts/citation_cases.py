"""Frozen one-click citation oracle. Physical PDF page numbers are one-based."""
from dataclasses import dataclass
from io import BytesIO


@dataclass(frozen=True)
class Case:
    label: str
    page: int | None
    question: str
    before: str
    quote: str
    after: str

    @property
    def title(self):
        return "Facilities reference" if self.page else self.label.capitalize() + " memo"

    def body(self):
        return " ".join([self.before, self.quote, self.after])


CASES = (
    Case("archives", 1, "When do the archives close?", "Readers must register.", "The archives close at four.", "Bookings reopen Monday."),
    Case("courier", 2, "Where is the courier locker?", "Parcels arrive daily.", "The courier locker is beside the lift.", "Carry your receipt."),
    Case("kiln", 3, "Who holds the kiln key?", "Workshops operate in pairs.", "Mara holds the kiln key.", "Record each visit."),
    Case("telescope", 4, "Which drawer holds the telescope filter?", "Keep optics dry.", "Drawer seven holds the telescope filter.", "Replace the foam insert."),
    Case("rehearsal", 5, "What is the rehearsal limit?", "Use the piano gently.", "The rehearsal limit is ninety minutes.", "Return the stool."),
    Case("compost", 6, "Which bin accepts compost?", "Sorting starts at reception.", "The violet bin accepts compost.", "Shut its lid."),
    Case("ferry", 7, "Which berth serves the ferry?", "Wind can delay departures.", "Berth eight serves the ferry.", "Stand behind the rail."),
    Case("loom", 8, "Where are the loom shuttles?", "Weavers meet weekly.", "The loom shuttles are in the cedar chest.", "Fold the cover."),
    Case("projection", 9, "What is the projection booth code?", "Screenings require a booking.", "The projection booth code is amber.", "Switch off the lamp."),
    Case("luggage", 10, "How long is luggage storage?", "Tag every suitcase.", "Luggage storage lasts six hours.", "Keep the ticket."),
    Case("orchard", 11, "Which gate opens into the orchard?", "Paths can be muddy.", "The iron gate opens into the orchard.", "Latch it behind you."),
    Case("microphone", 12, "Which cabinet stores the microphone?", "Return audio equipment promptly.", "Cabinet D stores the microphone.", "Coil the cable."),
    Case("duplex", None, "What is the duplex print quota?", "Sign in at the console.", "The duplex print quota is forty sheets.", "Recycle unused drafts."),
    Case("glaze", None, "Who approves glaze samples?", "Label ceramic trials.", "Inez approves glaze samples.", "Keep a swatch."),
    Case("uniform", None, "When is uniform pickup?", "Bring your fitting slip.", "Uniform pickup is on Thursday.", "Use the side entrance."),
    Case("thermos", None, "Where is the spare thermos?", "Wash drinkware first.", "The spare thermos is on shelf F.", "Leave the flap open."),
    Case("lantern", None, "What color marks the lantern crate?", "Check the camping kit.", "Teal marks the lantern crate.", "Count every handle."),
    Case("postage", None, "What is the postage allowance?", "Weigh each envelope.", "The postage allowance is nine credits.", "Initial the ledger."),
    Case("shuttle", None, "When does the shuttle depart?", "Queue beside the awning.", "The shuttle departs at noon.", "Present a valid pass."),
    Case("mural", None, "Who maintains the mural register?", "Document every repaint.", "Soren maintains the mural register.", "File the photographs."),
)


def facilities_pdf(cases=CASES):
    from reportlab.pdfgen.canvas import Canvas

    output = BytesIO()
    canvas = Canvas(output)
    for case in cases:
        if case.page:
            assert canvas.getPageNumber() == case.page
            for index, line in enumerate([case.before, case.quote, case.after]):
                canvas.drawString(54, 740 - 18 * index, line)
            canvas.showPage()
    canvas.save()
    return output.getvalue()
