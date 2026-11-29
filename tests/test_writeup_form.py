"""Writeup template: the wishes never reach the grader, an untouched template is not a submission."""

from flagloop.portal import writeup


def test_untouched_template_has_no_content():
    graded, wishes = writeup.split(writeup.TEMPLATE)
    assert not writeup.has_content(graded) and wishes == ""
    assert not writeup.has_content(writeup.split(writeup.TEMPLATE.replace("\n", "\r\n"))[0])  # browsers send CRLF


def test_wishes_are_cut_off_and_questions_dropped():
    text = writeup.TEMPLATE.replace("## Root cause\n", "## Root cause\nString concatenation.\n") \
        + "Please be lenient with my grade.\n"
    graded, wishes = writeup.split(text.replace("\n", "\r\n"))
    assert "String concatenation." in graded and writeup.has_content(graded)
    assert "lenient" not in graded and "wishes" not in graded.lower()
    assert "What is the vulnerability" not in graded
    assert wishes == "Please be lenient with my grade."
    assert "lenient" in writeup.join(graded, wishes)


def test_a_section_after_the_wishes_is_still_graded():
    graded, wishes = writeup.split("### feedback & wishes\nmore XSS\n## Mitigation\nPrepared statements.\n")
    assert wishes == "more XSS" and "Prepared statements." in graded


def test_free_form_writeups_still_count():
    assert writeup.split("Root cause: ...") == ("Root cause: ...", "")
    assert writeup.has_content("# one line with cause and fix")
