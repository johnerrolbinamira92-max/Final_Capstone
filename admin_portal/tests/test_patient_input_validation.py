import datetime
import importlib
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import pandas as pd
from streamlit.testing.v1 import AppTest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
encode = importlib.import_module("views.encode")
manage = importlib.import_module("views.manage")
record_tables = importlib.import_module("views.record_tables")


class PatientInputValidationTests(unittest.TestCase):
    def test_patient_record_section_scroll_restore_consumes_target(self):
        state = {
            manage.RECORD_SCROLL_TARGET_SECTION_KEY: "identifying",
        }
        with (
            patch.object(manage.st, "session_state", state),
            patch.object(manage.components, "html") as render_component,
        ):
            manage._render_view_record_section_scroll_restore()

        self.assertNotIn(manage.RECORD_SCROLL_TARGET_SECTION_KEY, state)
        script = render_component.call_args.args[0]
        self.assertIn("section-identifying", script)
        self.assertIn("window.parent.document", script)
        self.assertIn("parentWindow.requestAnimationFrame", script)
        self.assertIn("parentWindow.setTimeout", script)
        self.assertIn('behavior: "instant"', script)
        self.assertIn('block: "start"', script)
        self.assertEqual(render_component.call_args.kwargs["height"], 0)

    def test_patient_record_scroll_restore_keeps_return_session_compatibility(self):
        state = {
            manage.VIEW_RECORD_RESTORE_SECTION_KEY: "return_sessions",
        }
        with (
            patch.object(manage.st, "session_state", state),
            patch.object(manage.components, "html") as render_component,
        ):
            manage._render_view_record_section_scroll_restore()

        self.assertNotIn(manage.VIEW_RECORD_RESTORE_SECTION_KEY, state)
        self.assertIn(
            "section-return_sessions",
            render_component.call_args.args[0],
        )

    def test_mobile_number_requires_eleven_digits_starting_with_09(self):
        self.assertTrue(encode._is_valid_contact_number(""))
        self.assertTrue(encode._is_valid_contact_number("09123456789"))
        for value in ("0912345678", "091234567890", "09123A56789", "+639123456789"):
            with self.subTest(value=value):
                self.assertFalse(encode._is_valid_contact_number(value))

    def test_nonnegative_numeric_validation_rejects_invalid_values(self):
        self.assertTrue(encode._is_valid_nonnegative_number(None))
        self.assertTrue(encode._is_valid_nonnegative_number(25.5))
        self.assertFalse(encode._is_valid_nonnegative_number(-1))
        self.assertFalse(
            encode._is_valid_nonnegative_number(2.5, integer=True)
        )
        self.assertFalse(
            encode._is_valid_nonnegative_number(121, integer=True, max_value=120)
        )
        self.assertFalse(encode._is_valid_nonnegative_number(float("inf")))

    def test_admission_date_validation_accepts_past_and_rejects_future(self):
        today = datetime.date.today()
        base_values = {
            "contact_number": "09123456789",
            "calculated_age": 25,
            "household_member_count": 3,
            "annual_income": 1000,
            "poverty_threshold": 500,
            "family_composition": pd.DataFrame(
                columns=record_tables.FAMILY_COLUMNS
            ),
        }
        historical_date = datetime.date(1999, 12, 31)
        self.assertEqual(
            encode._encode_validation_errors(
                **base_values,
                admission_date=historical_date,
            ),
            [],
        )
        self.assertEqual(
            manage._view_section_validation_errors(
                "administration",
                {"date_registered": historical_date.isoformat()},
            ),
            [],
        )

        future_date = today + datetime.timedelta(days=1)
        self.assertIn(
            "Admission Date",
            " ".join(
                encode._encode_validation_errors(
                    **base_values,
                    admission_date=future_date,
                )
            ),
        )
        self.assertTrue(
            manage._view_section_validation_errors(
                "administration",
                {"date_registered": future_date.isoformat()},
            )
        )
        pre_minimum_date = datetime.date(1949, 12, 31)
        self.assertTrue(
            encode._encode_validation_errors(
                **base_values,
                admission_date=pre_minimum_date,
            )
        )

    def test_admission_date_is_saved_and_audited_on_record_updates(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            database_path = Path(temp_dir) / "patients.sqlite"
            connection = sqlite3.connect(database_path)
            connection.execute(
                """
                CREATE TABLE patients (
                    patient_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    patient_case_number TEXT,
                    date_registered TEXT,
                    status TEXT
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE admin_logs (
                    log_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    action_type TEXT,
                    details TEXT
                )
                """
            )
            connection.commit()
            connection.close()

            def connect():
                return sqlite3.connect(database_path)

            with patch.object(
                encode,
                "get_local_connection",
                side_effect=connect,
            ):
                patient_id = encode._save_patient_record(
                    {
                        "patient_case_number": "BOC-2026-0001",
                        "date_registered": "1999-12-31",
                    },
                    "Maya",
                    "Sample",
                )

            with patch.object(
                manage,
                "get_local_connection",
                side_effect=connect,
            ):
                manage._save_view_record_section(
                    patient_id,
                    {
                        "patient_case_number": "BOC-2026-0001",
                        "first_name": "Maya",
                        "last_name": "Sample",
                    },
                    "administration",
                    {
                        "date_registered": "2001-02-03",
                        "status": "Active",
                    },
                )

            connection = sqlite3.connect(database_path)
            try:
                record = connection.execute(
                    "SELECT date_registered, status FROM patients "
                    "WHERE patient_id = ?",
                    (patient_id,),
                ).fetchone()
                audit_actions = [
                    row[0]
                    for row in connection.execute(
                        "SELECT action_type FROM admin_logs"
                    ).fetchall()
                ]
            finally:
                connection.close()

        self.assertEqual(record, ("2001-02-03", "Active"))
        self.assertIn("PATIENT RECORD EDITED", audit_actions)

    def test_encode_submission_collects_contact_and_numeric_errors(self):
        errors = encode._encode_validation_errors(
            contact_number="09123A56789",
            calculated_age=121,
            household_member_count=2.5,
            annual_income=-1,
            poverty_threshold=float("inf"),
            family_composition=pd.DataFrame(columns=record_tables.FAMILY_COLUMNS),
        )

        self.assertEqual(len(errors), 5)
        self.assertTrue(any("Contact Number" in error for error in errors))
        self.assertTrue(any("Age" in error for error in errors))
        self.assertTrue(
            any("Household Members" in error for error in errors)
        )
        self.assertTrue(any("annual income" in error for error in errors))
        self.assertTrue(any("Poverty threshold" in error for error in errors))

    def test_family_age_and_monthly_income_are_validated_by_row(self):
        family = pd.DataFrame(
            [
                {"Age": 18, "Monthly Income": 1250.50},
                {"Age": 18.5, "Monthly Income": -1},
                {"Age": 121, "Monthly Income": "not a number"},
            ]
        )

        errors = record_tables.validate_family_composition(family)

        self.assertEqual(len(errors), 4)
        self.assertTrue(all("row 2" in errors[index].lower() for index in (0, 1)))
        self.assertTrue(all("row 3" in error.lower() for error in errors[2:]))

    def test_person_name_validation_accepts_names_and_rejects_digits_symbols(self):
        for value in ("José Ñuñez", "Anne-Marie O'Neil", "Dela Cruz Jr."):
            with self.subTest(value=value):
                self.assertTrue(record_tables.is_valid_person_name(value))
        for value in ("Mary2", "Jane_Doe", "John×Doe", "Ana/Lee", "---"):
            with self.subTest(value=value):
                self.assertFalse(record_tables.is_valid_person_name(value))

    def test_worker_name_validation_allows_digits_and_rejects_symbols(self):
        for value in ("Admin 1", "Admin 2", "Nurse Maria 2", "Nurse-Maria", "O'Neil"):
            with self.subTest(value=value):
                self.assertTrue(record_tables.is_valid_worker_name(value))
        for value in ("", "   ", "Admin/2", "Admin_2", "Admin@2"):
            with self.subTest(value=value):
                self.assertFalse(record_tables.is_valid_worker_name(value))

    def test_information_noted_by_options_use_admin_defaults(self):
        self.assertEqual(
            list(encode.INFORMATION_NOTED_BY_OPTIONS),
            ["Admin 1", "Admin 2"],
        )
        self.assertEqual(
            manage._information_noted_by_options(),
            ["Admin 1", "Admin 2"],
        )
        self.assertEqual(
            manage._information_noted_by_options("Former Admin"),
            ["Admin 1", "Admin 2", "Former Admin"],
        )

        errors = encode._encode_validation_errors(
            contact_number="09123456789",
            calculated_age=25,
            household_member_count=3,
            annual_income=1000,
            poverty_threshold=500,
            family_composition=pd.DataFrame(
                columns=record_tables.FAMILY_COLUMNS
            ),
            worker_name="Admin 2",
        )
        self.assertEqual(errors, [])

    def test_family_and_patient_name_errors_are_reported_on_save(self):
        family = pd.DataFrame(
            [{"Name": "Kid 2", "Age": 8, "Monthly Income": 0}]
        )
        family_errors = record_tables.validate_family_composition(family)
        self.assertEqual(len(family_errors), 1)
        self.assertIn("row 1", family_errors[0].lower())

        errors = encode._encode_validation_errors(
            contact_number="09123456789",
            calculated_age=25,
            household_member_count=3,
            annual_income=1000,
            poverty_threshold=500,
            family_composition=pd.DataFrame(
                columns=record_tables.FAMILY_COLUMNS
            ),
            name_fields={"First Name": "Ana2"},
        )
        self.assertEqual(len(errors), 1)
        self.assertIn("First Name", errors[0])

    def test_search_edit_sections_validate_person_and_worker_names(self):
        identifying_errors = manage._view_section_validation_errors(
            "identifying",
            {
                "first_name": "Juan3",
                "middle_name": "",
                "last_name": "Dela Cruz",
                "extension_name": "",
                "calculated_age": 25,
            },
        )
        worker_errors = manage._view_section_validation_errors(
            "referral",
            {"referral_noted_by": "Admin 2"},
        )

        self.assertEqual(len(identifying_errors), 1)
        self.assertEqual(len(worker_errors), 0)

    def test_dismissing_log_session_resets_substate_but_keeps_patient_open(self):
        state = {
            "manage_selected_patient_id": 42,
            "manage_return_session_patient_id": 42,
            "return-session-date-42": "2026-11-28",
            "return-session-complaint-patient-42": "Example",
        }

        self.assertTrue(manage._reset_return_session_substate(state, 42))
        self.assertEqual(state["manage_selected_patient_id"], 42)
        self.assertNotIn("manage_return_session_patient_id", state)
        self.assertNotIn("return-session-date-42", state)
        self.assertNotIn("return-session-complaint-patient-42", state)
        self.assertFalse(manage._reset_return_session_substate(state, 42))

    def test_clearing_restricted_name_lookup_resets_search(self):
        app = AppTest.from_string(
            "\n".join(
                [
                    "import streamlit as st",
                    "from views.manage import _clear_patient_name_lookup",
                    "st.text_input('Restricted Name Lookup', type='password', key='patient_name_lookup_query')",
                    "st.button('✕', key='clear-name', on_click=_clear_patient_name_lookup, disabled=not st.session_state.get('patient_name_lookup_query'))",
                ]
            )
        )
        app.session_state["patient_name_lookup_query"] = "Example Patient"
        app.run()

        app.button(key="clear-name").click().run()

        self.assertEqual(app.session_state["patient_name_lookup_query"], "")

    def test_manage_filters_collapse_preserves_active_values(self):
        record = {
            "patient_id": 1,
            "patient_case_number": "BOC-2026-0001",
            "first_name": "Test",
            "middle_name": "",
            "last_name": "Patient",
            "extension_name": "",
            "calculated_age": 30,
            "sex": "Female",
            "city_municipality": "City of Tabaco",
            "province": "Albay",
            "barangay": "San Roque",
        }
        connection = Mock()
        connection.execute.return_value.fetchall.return_value = [record]
        address_hierarchy = {
            "Albay": {
                "municipalities": [
                    {
                        "name": "City of Tabaco",
                        "barangays": [{"name": "San Roque"}],
                    }
                ]
            }
        }
        app = AppTest.from_string(
            "from views import manage\nmanage.show_manage_page()"
        )

        with (
            patch.object(manage, "get_local_connection", return_value=connection),
            patch.object(
                manage,
                "_load_bicol_address_hierarchy",
                return_value=address_hierarchy,
            ),
        ):
            app.run()
            self.assertFalse(app.exception)
            self.assertFalse(app.session_state["manage_filters_open"])

            app.button(key="manage-filters-toggle").click().run()
            app.selectbox(key="record_filter_province").select("Albay").run()
            app.selectbox(key="record_filter_city").select(
                "City of Tabaco"
            ).run()
            app.selectbox(key="record_filter_barangay").select(
                "San Roque"
            ).run()
            app.selectbox(key="record_filter_gender").select("Female").run()
            app.number_input(key="record_filter_minimum_age").set_value(20).run()
            app.number_input(key="record_filter_maximum_age").set_value(40).run()
            app.button(key="manage-filters-toggle").click().run()

        self.assertFalse(app.exception)
        self.assertFalse(app.session_state["manage_filters_open"])
        self.assertEqual(
            [
                app.session_state[key]
                for key in (
                    "record_filter_province",
                    "record_filter_city",
                    "record_filter_barangay",
                    "record_filter_gender",
                    "record_filter_minimum_age",
                    "record_filter_maximum_age",
                )
            ],
            ["Albay", "City of Tabaco", "San Roque", "Female", 20, 40],
        )


if __name__ == "__main__":
    unittest.main()
