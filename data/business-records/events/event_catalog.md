# Business event catalog

Nine families; 70 templates, including 14 routine background variants.

## Channel operations

| Template | Title | Record | Stage |
|---|---|---|---|
| channel_operations_01 | Launch a new {session_channel} campaign | Operations launched the scheduled campaign using existing product landing pages. | launch |
| channel_operations_02 | End the {session_channel} campaign | The scheduled campaign ended; no additional campaign traffic is being solicited. | end |
| channel_operations_03 | Pause the {session_channel} campaign | Operations temporarily paused the campaign. A resumption date has not been confirmed. | pause |
| channel_operations_04 | Resume the {session_channel} campaign | The previously paused campaign resumed using the existing landing pages. | recovery |
| channel_operations_05 | Refresh {session_channel} campaign creatives | Campaign copy and product creatives were replaced without changing the channel. | change |
| channel_operations_06 | Review {session_channel} campaign configuration | Link and configuration checks were completed without changing the campaign schedule. | routine |
| background_01 | Review {session_channel} campaign links | Operations reviewed destination links and tracking configuration for the current campaign. | routine |
| background_07 | Refresh {session_channel} campaign artwork | The campaign refreshed decorative artwork while retaining its targeting and delivery schedule. | routine |
| background_08 | Edit {session_channel} campaign copy | The content team corrected punctuation and wording in the current campaign copy. | routine |

## Website releases

| Template | Title | Record | Stage |
|---|---|---|---|
| website_release_01 | Release an updated checkout form | Input validation and submission logic were updated in the website checkout flow. | release |
| website_release_02 | Release updated cart interactions | Cart quantity editing and navigation back to product pages were updated. | release |
| website_release_03 | Update the product detail layout | Product information layout and the add-to-cart entry point were updated. | release |
| website_release_04 | Update category navigation | Navigation from the home page to department and product pages was updated. | release |
| website_release_05 | Release page style maintenance | Fonts and spacing were adjusted without deliberately changing prices or order processing rules. | routine |
| website_release_06 | Roll back the checkout form | The previous checkout form logic was restored. Follow-up observation is pending. | rollback |
| background_03 | Refresh storefront typography | The release adjusted font sizes and spacing in informational page sections. | routine |
| background_04 | Update product image presentation | The release adjusted image framing and caption alignment in the product gallery. | routine |

## Browser compatibility incidents

| Template | Title | Record | Stage |
|---|---|---|---|
| browser_incident_01 | Report checkout submission issues in {browser} | Support received reports that checkout did not continue after submission in {browser}. Investigation is pending. | observation |
| browser_incident_02 | Report cart interaction issues in {browser} | Users reported unexpected cart displays after quantity changes in {browser}. The affected scope is unconfirmed. | observation |
| browser_incident_03 | Report product page issues in {browser} | Support received reports that product details did not display correctly in {browser}. | observation |
| browser_incident_04 | Investigate {browser} compatibility | Engineering started reproducing reported {browser} issues. No cause has been confirmed. | investigation |
| browser_incident_05 | Deploy a {browser} compatibility fix | A browser interaction fix was deployed. Its effectiveness remains under observation. | recovery |
| browser_incident_06 | Complete a routine {browser} compatibility review | The scheduled compatibility review was completed without deploying a functional change. | routine |
| background_02 | Complete a {browser} compatibility review | Engineering completed a scheduled browser review and documented the results. | routine |

## Merchandising

| Template | Title | Record | Stage |
|---|---|---|---|
| merchandising_01 | Increase {category} recommendation placements | Home-page recommendations now feature more {category} products at their existing prices. | change |
| merchandising_02 | Reduce {category} recommendation placements | Home-page placements for {category} were reduced without changing product prices. | change |
| merchandising_03 | Reorder the {department} storefront | Product display order in the {department} storefront was updated using the existing catalog. | change |
| merchandising_04 | Feature {brand} products | The campaign page added {brand} product placements without a price discount. | launch |
| merchandising_05 | Launch {category} outfit recommendations | Related product pages now suggest existing complementary products without coupons or discounts. | release |
| merchandising_06 | Restore standard {category} placements | The special placement period ended and the standard recommendation arrangement was restored. | recovery |
| background_09 | Maintain {department} product display cards | The merchandising team adjusted ordering among otherwise equivalent product cards within existing placements. | routine |
| background_10 | Refresh {category} display captions | The merchandising team updated category captions and visual alignment in existing placements. | routine |

## Order operations

| Template | Title | Record | Stage |
|---|---|---|---|
| order_operations_01 | Add review for orders containing {category} | Orders containing {category} products entered an additional manual review step. Processing remains at whole-order grain. | change |
| order_operations_02 | Update order processing for {country} | The order processing workflow for customers in {country} was adjusted without changing product prices. | change |
| order_operations_03 | Receive cancellation requests involving {category} | Support received cancellation requests for orders containing {category}. Final outcomes remain subject to order records. | observation |
| order_operations_04 | Report delayed order reviews | Operations reported delayed manual reviews. Subsequent cancellations have not been confirmed. | observation |
| order_operations_05 | Restore standard order processing for {country} | The previously adjusted order workflow for {country} returned to standard operation. | recovery |
| order_operations_06 | Complete a routine order status review | Operations reconciled order statuses. This record does not establish payment failure or fraud findings. | routine |

## Product quality and returns

| Template | Title | Record | Stage |
|---|---|---|---|
| product_quality_01 | Receive sizing feedback for {category} | Support received reports that {category} sizing differed from expectations and is collecting related orders. | observation |
| product_quality_02 | Receive quality feedback for {brand} | Product quality feedback was received for {brand}. Scope and final resolution remain unconfirmed. | observation |
| product_quality_03 | Receive return requests involving {category} | Support received return requests involving {category}. Completion must be checked against order status and return timestamps. | observation |
| product_quality_04 | Update {category} product guidance | The product team added sizing and usage guidance for {category} without changing prices. | change |
| product_quality_05 | Update inspection procedures for {brand} | Product inspection procedures were adjusted after earlier feedback. Results remain under observation. | recovery |
| product_quality_06 | Complete routine {category} service follow-up | The scheduled service follow-up was completed without confirming a new quality issue. | routine |
| background_05 | Clarify {category} sizing guidance | The content team clarified sizing terminology for existing product descriptions. | routine |
| background_06 | Refresh {category} care instructions | The content team corrected formatting and wording in product care instructions. | routine |

## Warehouse fulfillment

| Template | Title | Record | Stage |
|---|---|---|---|
| fulfillment_01 | Adjust operations at {distribution_center} | The warehouse temporarily adjusted operations. Some pending orders may ship later. | change |
| fulfillment_02 | Receive shipping wait reports for {distribution_center} | Operations received shipping wait reports involving products assigned to this warehouse and is checking order timestamps. | observation |
| fulfillment_03 | Receive delivery wait reports for {distribution_center} | Support received delivery wait reports involving this warehouse. A carrier-specific cause has not been established. | observation |
| fulfillment_04 | Start backlog processing at {distribution_center} | The warehouse allocated additional work to pending shipments. Completion remains subject to order records. | change |
| fulfillment_05 | Resume standard operations at {distribution_center} | Standard operations resumed while previously pending orders remain under follow-up. | recovery |
| fulfillment_06 | Inspect routine operations at {distribution_center} | Routine checks were completed without changing product-to-warehouse assignments. | routine |
| background_11 | Update {distribution_center} procedure notes | The warehouse updated handling instructions and staff documentation for its established workflow. | routine |
| background_12 | Inspect {distribution_center} work areas | The warehouse completed scheduled work-area checks and filed the inspection record. | routine |

## Instrumentation and collection

| Template | Title | Record | Stage |
|---|---|---|---|
| instrumentation_01 | Update purchase event tracking | Purchase event reporting configuration was updated without changing transaction creation or order status logic. | release |
| instrumentation_02 | Report purchase collection issues in {browser} | The data team observed possible missing purchase reports in {browser} and is reconciling against transactions. | observation |
| instrumentation_03 | Report session collection issues in {browser} | Some page events in {browser} may not have been reported completely. Session coverage is under review. | observation |
| instrumentation_04 | Update {session_channel} source parsing | Session source parsing was updated. Historical user acquisition sources are not directly changed by this configuration. | change |
| instrumentation_05 | Report possible duplicate page events | Possible duplicate page reports were observed. Event identifiers and within-session sequences are being checked. | observation |
| instrumentation_06 | Repair {browser} collection configuration | The collection configuration was repaired without claiming that all historical missing logs were backfilled. | recovery |
| instrumentation_07 | Complete a routine collection review | The collection pipeline was checked without changing event reporting configuration. | routine |

## Acquisition and retention operations

| Template | Title | Record | Stage |
|---|---|---|---|
| customer_operations_01 | Launch {acquisition_channel} registration outreach | Registration outreach started in this acquisition channel without assuming immediate purchases by new users. | launch |
| customer_operations_02 | Pause {acquisition_channel} registration outreach | The current outreach was paused. Existing users retain their historical acquisition source. | pause |
| customer_operations_03 | Update registration outreach for {country} | Registration guidance for the region was adjusted without changing user identities or historical orders. | change |
| customer_operations_04 | Launch returning-buyer product reminders | Product reminders were sent to customers with previous purchases without coupons or discounts. | launch |
| customer_operations_05 | End returning-buyer product reminders | The scheduled reminder campaign ended. Historical purchases remain unchanged. | end |
| customer_operations_06 | Update registration instructions | Registration instructions were revised without adding a discount or registration reward. | routine |
| customer_operations_07 | Complete routine customer operations follow-up | Routine follow-up was completed without changing acquisition or retention outreach. | routine |
| background_13 | Complete scheduled customer follow-up | Customer operations completed routine service follow-up and archived the responses. | routine |
| background_14 | Refresh registration help text | The support team clarified instructions in the registration help page. | routine |

